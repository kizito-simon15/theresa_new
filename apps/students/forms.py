from django import forms
from django.utils.translation import gettext_lazy as _

from .models import Student


class StudentForm(forms.ModelForm):
    class Meta:
        model = Student
        fields = [
            "registration_number",
            "current_status",
            "firstname",
            "middle_name",
            "surname",
            "gender",
            "date_of_birth",
            "current_class",
            "date_of_admission",
            "category",
            "guardian1_mobile_number",
            "guardian2_mobile_number",
            "has_nhif",
            "nhif_source",
            "nhif_number",
            "address",
            "others",
            "passport",
            "parent_student_id",
            "completed",
        ]
        widgets = {
            "registration_number": forms.TextInput(
                attrs={
                    "class": "form-control shadow-sm",
                    "placeholder": "Registration number (any format)",
                }
            ),
            "current_status": forms.Select(attrs={"class": "form-control shadow-sm"}),
            "firstname": forms.TextInput(
                attrs={"class": "form-control shadow-sm", "placeholder": "First Name"}
            ),
            "middle_name": forms.TextInput(
                attrs={"class": "form-control shadow-sm", "placeholder": "Middle Name"}
            ),
            "surname": forms.TextInput(
                attrs={"class": "form-control shadow-sm", "placeholder": "Surname"}
            ),
            "gender": forms.Select(attrs={"class": "form-control shadow-sm"}),
            "date_of_birth": forms.DateInput(
                attrs={"type": "date", "class": "form-control shadow-sm"}
            ),
            "current_class": forms.Select(attrs={"class": "form-control shadow-sm"}),
            "date_of_admission": forms.DateInput(
                attrs={"type": "date", "class": "form-control shadow-sm"}
            ),
            "category": forms.Select(attrs={"class": "form-control shadow-sm"}),
            "guardian1_mobile_number": forms.TextInput(
                attrs={
                    "class": "form-control shadow-sm",
                    "placeholder": "Guardian 1 Mobile (+255XXXXXXXXX)",
                }
            ),
            "guardian2_mobile_number": forms.TextInput(
                attrs={
                    "class": "form-control shadow-sm",
                    "placeholder": "Guardian 2 Mobile (Optional, +255XXXXXXXXX)",
                }
            ),
            "has_nhif": forms.CheckboxInput(attrs={"class": "form-check-input custom-toggle"}),
            "nhif_source": forms.Select(attrs={"class": "form-control shadow-sm"}),
            "nhif_number": forms.TextInput(
                attrs={"class": "form-control shadow-sm", "placeholder": "NHIF Number"}
            ),
            "address": forms.Textarea(
                attrs={"class": "form-control shadow-sm", "rows": 2, "placeholder": "Address"}
            ),
            "others": forms.Textarea(
                attrs={
                    "class": "form-control shadow-sm",
                    "rows": 2,
                    "placeholder": "Additional Information",
                }
            ),
            "passport": forms.ClearableFileInput(attrs={"class": "form-control shadow-sm"}),
            "parent_student_id": forms.NumberInput(
                attrs={"class": "form-control shadow-sm", "placeholder": "Parent Student ID"}
            ),
            "completed": forms.CheckboxInput(attrs={"class": "form-check-input custom-toggle"}),
        }

    # ---------- Field-level validation ----------
    def clean_registration_number(self):
        """
        Accept any non-empty text; uniqueness is enforced by the model.
        """
        reg = (self.cleaned_data.get("registration_number") or "").strip()
        if not reg:
            raise forms.ValidationError(_("Registration number is required."))
        return reg

    def clean_guardian1_mobile_number(self):
        phone = (self.cleaned_data.get("guardian1_mobile_number") or "").strip()
        if phone and not phone.startswith("+255"):
            raise forms.ValidationError(_("Guardian 1's mobile number must start with +255."))
        return phone

    def clean_guardian2_mobile_number(self):
        phone = (self.cleaned_data.get("guardian2_mobile_number") or "").strip()
        if phone and not phone.startswith("+255"):
            raise forms.ValidationError(_("Guardian 2's mobile number must start with +255."))
        return phone

    def clean_date_of_birth(self):
        dob = self.cleaned_data.get("date_of_birth")
        if dob is None:
            raise forms.ValidationError(_("Date of birth is required."))
        return dob

    # ---------- Cross-field validation ----------
    def clean(self):
        cleaned = super().clean()
        has_nhif = cleaned.get("has_nhif")
        nhif_source = cleaned.get("nhif_source")
        nhif_number = cleaned.get("nhif_number")

        if has_nhif:
            if not nhif_source:
                self.add_error("nhif_source", _("NHIF source is required if the student has NHIF."))
            if not nhif_number:
                self.add_error("nhif_number", _("NHIF number is required if the student has NHIF."))
        else:
            # If user filled NHIF fields without checking the toggle, prompt them.
            if nhif_source or nhif_number:
                self.add_error(
                    "has_nhif",
                    _("Please confirm if the student has NHIF coverage to provide NHIF details."),
                )

        return cleaned
