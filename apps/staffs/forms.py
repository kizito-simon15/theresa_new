from __future__ import annotations

from decimal import Decimal

from django import forms
from django.core.exceptions import ValidationError

from apps.corecode.models import AcademicSession, AcademicTerm
from .models import Staff, StaffAttendance, ClassTeacherAssignment


def _current_object(model):
    """
    Try to get the current object safely across projects that may use:
    - current=True
    - is_current=True
    - active=True
    - is_active=True
    """
    for flag in ("current", "is_current"):
        try:
            obj = model.objects.filter(**{flag: True}).order_by("-id").first()
            if obj:
                return obj
        except Exception:
            pass

    for flag in ("active", "is_active"):
        try:
            obj = model.objects.filter(**{flag: True}).order_by("-id").first()
            if obj:
                return obj
        except Exception:
            pass

    return None


# ──────────────────────────────────────────────────────────────
# MAIN STAFF FORM
# ──────────────────────────────────────────────────────────────
class StaffForm(forms.ModelForm):
    class Meta:
        model = Staff
        exclude = ["staff_id"]  # auto-generated
        widgets = {
            "date_of_birth": forms.DateInput(
                attrs={"type": "date", "class": "form-control"}
            ),
            "date_of_admission": forms.DateInput(
                attrs={"type": "date", "class": "form-control"}
            ),
            "contract_start_date": forms.DateInput(
                attrs={"type": "date", "class": "form-control"}
            ),
            "contract_end_date": forms.DateInput(
                attrs={"type": "date", "class": "form-control"}
            ),
            "current_status": forms.Select(attrs={"class": "form-select"}),
            "gender": forms.Select(attrs={"class": "form-select"}),
            "staff_category": forms.Select(attrs={"class": "form-select"}),
            "department": forms.Select(attrs={"class": "form-select"}),
            "firstname": forms.TextInput(attrs={"class": "form-control"}),
            "middle_name": forms.TextInput(attrs={"class": "form-control"}),
            "surname": forms.TextInput(attrs={"class": "form-control"}),
            "job_title": forms.TextInput(attrs={"class": "form-control"}),
            "salary": forms.NumberInput(
                attrs={"class": "form-control", "step": "0.01"}
            ),
            "special_allowance": forms.NumberInput(
                attrs={"class": "form-control", "step": "0.01"}
            ),
            "mobile_number": forms.TextInput(attrs={"class": "form-control"}),
            "emergency_contact_number": forms.TextInput(
                attrs={"class": "form-control"}
            ),
            "email": forms.EmailInput(attrs={"class": "form-control"}),
            "bank_name": forms.TextInput(attrs={"class": "form-control"}),
            "bank_account_number": forms.TextInput(attrs={"class": "form-control"}),
            "bank_branch": forms.TextInput(attrs={"class": "form-control"}),
            "registration_number": forms.TextInput(attrs={"class": "form-control"}),
            "guarantor": forms.TextInput(attrs={"class": "form-control"}),
            "contract_duration": forms.TextInput(attrs={"class": "form-control"}),
            "nida_id": forms.TextInput(attrs={"class": "form-control"}),
            "tin_number": forms.TextInput(attrs={"class": "form-control"}),
            "address": forms.Textarea(
                attrs={"class": "form-control", "rows": 3}
            ),
            "others": forms.Textarea(
                attrs={"class": "form-control", "rows": 3}
            ),
            "has_helsb": forms.CheckboxInput(
                attrs={"class": "form-check-input"}
            ),
            "helsb_rate": forms.NumberInput(
                attrs={"class": "form-control", "step": "0.01"}
            ),
            "passport_photo": forms.FileInput(
                attrs={"class": "form-control"}
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        if not self.instance.mobile_number:
            self.fields["mobile_number"].initial = "+255"
        if not self.instance.emergency_contact_number:
            self.fields["emergency_contact_number"].initial = "+255"

        self.fields["helsb_rate"].label = "HELSB rate (%)"
        self.fields["special_allowance"].label = "Special Allowance (TZS)"

    def clean_registration_number(self):
        reg = self.cleaned_data.get("registration_number")
        if reg and Staff.objects.filter(
            registration_number=reg
        ).exclude(pk=self.instance.pk).exists():
            raise ValidationError("This registration number is already in use.")
        return reg

    def clean_email(self):
        email = self.cleaned_data.get("email")
        if email and Staff.objects.filter(email=email).exclude(
            pk=self.instance.pk
        ).exists():
            raise ValidationError("This email is already in use.")
        return email

    def clean_salary(self):
        value = self.cleaned_data.get("salary")
        if value is not None and value < Decimal("0"):
            raise ValidationError("Salary cannot be negative.")
        return value

    def clean_special_allowance(self):
        value = self.cleaned_data.get("special_allowance")
        if value is not None and value < Decimal("0"):
            raise ValidationError("Special allowance cannot be negative.")
        return value

    def clean_helsb_rate(self):
        value = self.cleaned_data.get("helsb_rate")
        if value is not None and value < Decimal("0"):
            raise ValidationError("HELSB rate cannot be negative.")
        return value

    def clean(self):
        cleaned = super().clean()

        start = cleaned.get("contract_start_date")
        end = cleaned.get("contract_end_date")

        if start and end and end < start:
            self.add_error(
                "contract_end_date",
                "Contract end date cannot be earlier than contract start date.",
            )

        return cleaned


# ──────────────────────────────────────────────────────────────
# ATTENDANCE TICK FORM
# ──────────────────────────────────────────────────────────────
class StaffAttendanceForm(forms.ModelForm):
    class Meta:
        model = StaffAttendance
        fields = ["is_present"]
        widgets = {
            "is_present": forms.CheckboxInput(
                attrs={"class": "form-check-input"}
            )
        }
        labels = {"is_present": "Mark attendance"}


# ──────────────────────────────────────────────────────────────
# CLASS TEACHER ASSIGNMENT FORM
# ──────────────────────────────────────────────────────────────
class ClassTeacherAssignmentForm(forms.ModelForm):
    class Meta:
        model = ClassTeacherAssignment
        fields = [
            "student_class",
            "staff",
            "academic_session",
            "academic_term",
            "is_active",
        ]
        widgets = {
            "student_class": forms.Select(attrs={"class": "form-select"}),
            "staff": forms.Select(attrs={"class": "form-select"}),
            "academic_session": forms.Select(attrs={"class": "form-select"}),
            "academic_term": forms.Select(attrs={"class": "form-select"}),
            "is_active": forms.CheckboxInput(
                attrs={"class": "form-check-input"}
            ),
        }
        help_texts = {
            "is_active": (
                "Only one active class teacher is allowed per class, session and term."
            )
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # Only ACTIVE teaching staff should appear here
        self.fields["staff"].queryset = Staff.objects.filter(
            staff_category="teaching",
            current_status="active",
        ).order_by("surname", "firstname")

        self.fields["student_class"].queryset = (
            self.fields["student_class"].queryset.order_by("name")
        )
        self.fields["academic_session"].queryset = AcademicSession.objects.all().order_by(
            "-id"
        )
        self.fields["academic_term"].queryset = AcademicTerm.objects.all().order_by("id")

        self.fields["student_class"].label = "Class"
        self.fields["staff"].label = "Class Teacher"
        self.fields["academic_session"].label = "Academic Session"
        self.fields["academic_term"].label = "Academic Term"
        self.fields["is_active"].label = "Active assignment"

        # Defaults on create: current session & term
        if not self.instance.pk:
            current_session = _current_object(AcademicSession)
            current_term = _current_object(AcademicTerm)

            if current_session:
                self.fields["academic_session"].initial = current_session
            if current_term:
                self.fields["academic_term"].initial = current_term

            self.fields["is_active"].initial = True

    def clean_staff(self):
        staff = self.cleaned_data.get("staff")
        if not staff:
            return staff

        if staff.staff_category != "teaching":
            raise ValidationError("Only teaching staff can be assigned as class teacher.")

        if staff.current_status != "active":
            raise ValidationError("Only active staff can be assigned as class teacher.")

        return staff

    def clean(self):
        cleaned = super().clean()

        klass = cleaned.get("student_class")
        staff = cleaned.get("staff")
        session = cleaned.get("academic_session")
        term = cleaned.get("academic_term")
        is_active = cleaned.get("is_active")

        if not all([klass, staff, session, term]):
            return cleaned

        # Only block if this record is intended to be active.
        # Inactive records are allowed for history.
        if is_active:
            qs = ClassTeacherAssignment.objects.filter(
                student_class=klass,
                academic_session=session,
                academic_term=term,
                is_active=True,
            )
            if self.instance.pk:
                qs = qs.exclude(pk=self.instance.pk)

            if qs.exists():
                existing = qs.select_related("staff").first()
                teacher_name = str(existing.staff) if existing and existing.staff else "another teacher"
                raise ValidationError(
                    f"This class already has an active class teacher for the selected "
                    f"session and term ({teacher_name}). "
                    f"First edit/deactivate the current assignment before saving a new active one."
                )

        return cleaned