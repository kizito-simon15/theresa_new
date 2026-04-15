from __future__ import annotations

import logging
import re
from itertools import chain
from typing import Any

from django import forms
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from .models import (
    AcademicUser,
    BursorUser,
    CustomUser,
    HeadTeacherUser,
    ParentUser,
    SecretaryUser,
    TeacherUser,
    UserProfile,
)
from apps.staffs.models import Staff, TZ_PHONE_REGEX
from apps.students.models import Student

logger = logging.getLogger(__name__)

BASE_ATTRS = {"class": "form-control"}
PW_REGEX = re.compile(r"^(?=.*[A-Za-z])(?=.*\d)[A-Za-z\d]{6,}$")
MAX_AVATAR_MB = 3


# ------------------------------------------------------------
# HELPERS
# ------------------------------------------------------------
def _apply_bootstrap(form: forms.Form) -> None:
    for field in form.fields.values():
        existing = field.widget.attrs
        css = existing.get("class", "")
        if css:
            field.widget.attrs["class"] = f"{css} {BASE_ATTRS['class']}".strip()
        else:
            field.widget.attrs["class"] = BASE_ATTRS["class"]


def _tz_format(num: str) -> str:
    if not num:
        return num
    num = str(num).strip()
    if num.startswith("+255"):
        return num
    digits = "".join(filter(str.isdigit, num))[-9:]
    return f"+255{digits}" if digits else num


def _all_staff_account_ids(exclude_user_pk: int | None = None) -> set[int]:
    ids = set()

    models_to_check = [
        TeacherUser,
        BursorUser,
        SecretaryUser,
        AcademicUser,
        HeadTeacherUser,
    ]

    for model in models_to_check:
        qs = model.objects.all()
        if exclude_user_pk is not None:
            qs = qs.exclude(pk=exclude_user_pk)
        ids.update(qs.values_list("staff_id", flat=True))

    return {x for x in ids if x}


def _all_parent_student_ids(exclude_user_pk: int | None = None) -> set[int]:
    qs = ParentUser.objects.exclude(student__isnull=True)
    if exclude_user_pk is not None:
        qs = qs.exclude(pk=exclude_user_pk)
    return set(qs.values_list("student_id", flat=True))


def _student_label(student: Student) -> str:
    first = getattr(student, "firstname", "") or getattr(student, "first_name", "")
    middle = getattr(student, "middle_name", "")
    last = getattr(student, "surname", "") or getattr(student, "last_name", "")
    reg = getattr(student, "registration_number", "") or getattr(student, "admission_no", "")
    full = " ".join([x for x in [first, middle, last] if x]).strip()
    return f"{full} ({reg})" if reg else (full or f"Student #{student.pk}")


def _staff_label(staff: Staff) -> str:
    first = getattr(staff, "firstname", "") or getattr(staff, "first_name", "")
    middle = getattr(staff, "middle_name", "")
    last = getattr(staff, "surname", "") or getattr(staff, "last_name", "")
    return " ".join([x for x in [first, middle, last] if x]).strip() or f"Staff #{staff.pk}"


# ------------------------------------------------------------
# BASE FORMS
# ------------------------------------------------------------
class _BaseModelForm(forms.ModelForm):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        _apply_bootstrap(self)


class _UsernameNormalizeMixin:
    def clean_username(self) -> str:
        username = (self.cleaned_data.get("username") or "").strip().upper()
        if not username:
            raise ValidationError(_("Username is required."))
        if len(username) > 10:
            raise ValidationError(_("Username must be at most 10 characters."))
        return username


class _BaseUserCreation(_UsernameNormalizeMixin, UserCreationForm, _BaseModelForm):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)

        pw_attrs = {
            "class": "form-control password-input",
            "autocomplete": "new-password",
            "minlength": 6,
            "pattern": PW_REGEX.pattern,
        }
        if "password1" in self.fields:
            self.fields["password1"].widget.attrs.update(pw_attrs)
        if "password2" in self.fields:
            self.fields["password2"].widget.attrs.update(pw_attrs)

    def clean_password2(self) -> str:
        password = super().clean_password2()
        if not PW_REGEX.match(password):
            raise ValidationError(
                _("Password must be at least 6 characters long and contain both letters and numbers."),
                code="weak_password",
            )
        return password


# ------------------------------------------------------------
# LOGIN FORM
# ------------------------------------------------------------
class LoginUsernameNormalizeForm(AuthenticationForm):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        _apply_bootstrap(self)

    def clean_username(self) -> str:
        return (self.cleaned_data.get("username") or "").strip().upper()

    def confirm_login_allowed(self, user):
        logger.info(
            "Login allowed check user=%s active=%s staff=%s superuser=%s model=%s",
            getattr(user, "username", "?"),
            getattr(user, "is_active", "?"),
            getattr(user, "is_staff", "?"),
            getattr(user, "is_superuser", "?"),
            user.__class__.__name__,
        )
        return super().confirm_login_allowed(user)


# ------------------------------------------------------------
# GENERIC USER FORM
# ------------------------------------------------------------
class CustomUserCreationForm(_BaseUserCreation):
    class Meta:
        model = CustomUser
        fields = ["username", "password1", "password2"]


# ------------------------------------------------------------
# PARENT FORMS
# ------------------------------------------------------------
class ParentUserCreationForm(_BaseUserCreation):
    student = forms.ModelChoiceField(queryset=Student.objects.none())
    parent_first_name = forms.CharField(max_length=200)
    parent_middle_name = forms.CharField(max_length=200, required=False)
    parent_last_name = forms.CharField(max_length=200)

    class Meta:
        model = ParentUser
        fields = [
            "username",
            "password1",
            "password2",
            "student",
            "parent_first_name",
            "parent_middle_name",
            "parent_last_name",
        ]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)

        used_student_ids = _all_parent_student_ids()
        self.fields["student"].queryset = Student.objects.exclude(id__in=used_student_ids).order_by("firstname", "middle_name", "surname")
        self.fields["student"].label_from_instance = _student_label

    def clean_student(self) -> Student:
        student = self.cleaned_data["student"]
        if ParentUser.objects.filter(student=student).exists():
            raise ValidationError(_("This student already has a parent account."))
        return student


class ParentUserUpdateForm(_UsernameNormalizeMixin, _BaseModelForm):
    student = forms.ModelChoiceField(queryset=Student.objects.none())
    password1 = forms.CharField(
        required=False,
        widget=forms.PasswordInput(attrs={"class": "form-control", "autocomplete": "new-password"}),
        help_text="Leave blank if you do not want to change password.",
    )
    password2 = forms.CharField(
        required=False,
        widget=forms.PasswordInput(attrs={"class": "form-control", "autocomplete": "new-password"}),
        help_text="Repeat the new password.",
    )

    class Meta:
        model = ParentUser
        fields = [
            "username",
            "student",
            "parent_first_name",
            "parent_middle_name",
            "parent_last_name",
            "is_active",
        ]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)

        used_student_ids = _all_parent_student_ids(exclude_user_pk=self.instance.pk if self.instance else None)
        qs = Student.objects.exclude(id__in=used_student_ids)

        if self.instance and self.instance.student_id:
            qs = (qs | Student.objects.filter(pk=self.instance.student_id)).distinct()

        self.fields["student"].queryset = qs.order_by("firstname", "middle_name", "surname")
        self.fields["student"].label_from_instance = _student_label

    def clean_student(self) -> Student:
        student = self.cleaned_data["student"]
        qs = ParentUser.objects.filter(student=student)
        if self.instance and self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise ValidationError(_("This student already has a parent account."))
        return student

    def clean(self):
        cleaned = super().clean()
        pw1 = cleaned.get("password1") or ""
        pw2 = cleaned.get("password2") or ""

        if pw1 or pw2:
            if pw1 != pw2:
                raise ValidationError(_("The two password fields did not match."))
            if not PW_REGEX.match(pw1):
                raise ValidationError(
                    _("Password must be at least 6 characters long and contain both letters and numbers.")
                )
        return cleaned

    def save(self, commit=True):
        user: ParentUser = super().save(commit=False)

        new_password = self.cleaned_data.get("password1")
        if new_password:
            user.set_password(new_password)

        if commit:
            user.save()
        return user


# ------------------------------------------------------------
# STAFF ACCOUNT CREATE FORMS
# ------------------------------------------------------------
class StaffUserCreationForm(_BaseUserCreation):
    staff = forms.ModelChoiceField(queryset=Staff.objects.none())

    class Meta:
        model = CustomUser
        fields = ["username", "password1", "password2", "staff"]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)

        used_staff_ids = _all_staff_account_ids()
        self.fields["staff"].queryset = Staff.objects.exclude(id__in=used_staff_ids).order_by("surname", "firstname")
        self.fields["staff"].label_from_instance = _staff_label

    def clean_staff(self) -> Staff:
        staff = self.cleaned_data["staff"]
        if staff.pk in _all_staff_account_ids():
            raise ValidationError(_("This staff member already has a system account."))
        return staff

    def save(self, commit=True):
        user = super().save(commit=False)
        user.is_active = False
        if commit:
            user.save()
        return user


class TeacherUserCreationForm(StaffUserCreationForm):
    class Meta(StaffUserCreationForm.Meta):
        model = TeacherUser

    def save(self, commit=True):
        user = super().save(commit=False)
        user.is_active = True
        if commit:
            user.save()
        return user


class BursorUserCreationForm(StaffUserCreationForm):
    class Meta(StaffUserCreationForm.Meta):
        model = BursorUser


class SecretaryUserCreationForm(StaffUserCreationForm):
    class Meta(StaffUserCreationForm.Meta):
        model = SecretaryUser


class AcademicUserCreationForm(StaffUserCreationForm):
    class Meta(StaffUserCreationForm.Meta):
        model = AcademicUser


class HeadTeacherUserCreationForm(StaffUserCreationForm):
    class Meta(StaffUserCreationForm.Meta):
        model = HeadTeacherUser


# ------------------------------------------------------------
# PROFILE FORMS
# ------------------------------------------------------------
class ProfilePictureForm(_BaseModelForm):
    class Meta:
        model = UserProfile
        fields = ["avatar"]


class UserProfileForm(_BaseModelForm):
    phone = forms.CharField(required=False, validators=[TZ_PHONE_REGEX], help_text="Format +255XXXXXXXXX")
    whatsapp = forms.CharField(required=False, validators=[TZ_PHONE_REGEX], help_text="Format +255XXXXXXXXX")
    avatar = forms.ImageField(required=False, help_text="Max size ~3MB")
    remove_avatar = forms.BooleanField(required=False, initial=False)
    profile_picture = forms.ImageField(required=False, help_text="Optional copy to account image")

    class Meta:
        model = UserProfile
        fields = [
            "full_name",
            "phone",
            "whatsapp",
            "address",
            "bio",
            "avatar",
            "remove_avatar",
            "profile_picture",
        ]
        widgets = {
            "full_name": forms.TextInput(attrs={"class": "form-control"}),
            "address": forms.Textarea(attrs={"rows": 3, "class": "form-control"}),
            "bio": forms.Textarea(attrs={"rows": 4, "class": "form-control"}),
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.user = kwargs.pop("user", None)
        super().__init__(*args, **kwargs)

    def clean_phone(self):
        v = self.cleaned_data.get("phone", "")
        return _tz_format(v) if v else v

    def clean_whatsapp(self):
        v = self.cleaned_data.get("whatsapp", "")
        return _tz_format(v) if v else v

    def _validate_image(self, f, label="Image"):
        if not f:
            return
        size_mb = (getattr(f, "size", 0) or 0) / (1024 * 1024)
        if size_mb > MAX_AVATAR_MB:
            raise ValidationError(f"{label} is too large ({size_mb:.1f}MB). Max is {MAX_AVATAR_MB}MB.")
        ctype = getattr(f, "content_type", "") or ""
        if ctype and not ctype.startswith("image/"):
            raise ValidationError(f"{label} must be an image.")

    def clean(self):
        cleaned = super().clean()
        self._validate_image(cleaned.get("avatar"), "Avatar")
        self._validate_image(cleaned.get("profile_picture"), "Account picture")
        return cleaned

    def save(self, commit=True):
        profile: UserProfile = super().save(commit=False)

        if self.cleaned_data.get("remove_avatar"):
            profile.avatar = None

        avatar = self.cleaned_data.get("avatar")
        if avatar:
            profile.avatar = avatar

        profile_picture = self.cleaned_data.get("profile_picture")
        if profile_picture and self.user:
            self.user.profile_picture = profile_picture
            if commit:
                self.user.save(update_fields=["profile_picture"])

        if commit:
            profile.save()
        return profile


class ProfileUpdateForm(forms.ModelForm):
    profile_picture = forms.ImageField(required=False)

    class Meta:
        model = UserProfile
        fields = ["full_name", "phone", "whatsapp", "address", "bio"]
        widgets = {
            "bio": forms.Textarea(attrs={"rows": 4, "class": "form-control"}),
            "phone": forms.TextInput(attrs={"class": "form-control"}),
            "whatsapp": forms.TextInput(attrs={"class": "form-control"}),
            "address": forms.Textarea(attrs={"rows": 3, "class": "form-control"}),
            "full_name": forms.TextInput(attrs={"class": "form-control"}),
        }

    def save(self, commit=True):
        profile: UserProfile = super().save(commit=False)
        pic = self.cleaned_data.get("profile_picture")
        if pic:
            profile.avatar = pic
        if commit:
            profile.save()
        return profile


class StaffProfileForm(_BaseModelForm):
    mobile_number = forms.CharField(required=False, validators=[TZ_PHONE_REGEX], help_text="Format +255XXXXXXXXX")
    emergency_contact_number = forms.CharField(required=False, validators=[TZ_PHONE_REGEX], help_text="Format +255XXXXXXXXX")

    class Meta:
        model = Staff
        fields = [
            "passport_photo",
            "mobile_number",
            "address",
            "emergency_contact_name",
            "emergency_contact_number",
            "guarantor",
        ]

    def clean_mobile_number(self):
        v = self.cleaned_data.get("mobile_number", "")
        return _tz_format(v) if v else v

    def clean_emergency_contact_number(self):
        v = self.cleaned_data.get("emergency_contact_number", "")
        return _tz_format(v) if v else v


# ------------------------------------------------------------
# STAFF ACCOUNT UPDATE FORMS
# ------------------------------------------------------------
class StaffUserUpdateForm(_UsernameNormalizeMixin, _BaseModelForm):
    staff = forms.ModelChoiceField(queryset=Staff.objects.none(), required=True)

    class Meta:
        model = CustomUser
        fields = ["username", "staff", "is_active"]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)

        exclude_pk = self.instance.pk if self.instance and self.instance.pk else None
        used_staff_ids = _all_staff_account_ids(exclude_user_pk=exclude_pk)

        qs = Staff.objects.exclude(id__in=used_staff_ids)
        current_staff_id = getattr(self.instance, "staff_id", None)
        if current_staff_id:
            qs = (qs | Staff.objects.filter(pk=current_staff_id)).distinct()

        self.fields["staff"].queryset = qs.order_by("surname", "firstname")
        self.fields["staff"].label_from_instance = _staff_label

    def clean_staff(self) -> Staff:
        staff = self.cleaned_data["staff"]
        exclude_pk = self.instance.pk if self.instance and self.instance.pk else None
        used_staff_ids = _all_staff_account_ids(exclude_user_pk=exclude_pk)
        if staff.pk in used_staff_ids:
            raise ValidationError(_("This staff member already has a system account."))
        return staff


class TeacherUserUpdateForm(StaffUserUpdateForm):
    class Meta(StaffUserUpdateForm.Meta):
        model = TeacherUser


class BursorUserUpdateForm(StaffUserUpdateForm):
    class Meta(StaffUserUpdateForm.Meta):
        model = BursorUser


class SecretaryUserUpdateForm(StaffUserUpdateForm):
    class Meta(StaffUserUpdateForm.Meta):
        model = SecretaryUser


class AcademicUserUpdateForm(StaffUserUpdateForm):
    class Meta(StaffUserUpdateForm.Meta):
        model = AcademicUser


class HeadTeacherUserUpdateForm(StaffUserUpdateForm):
    class Meta(StaffUserUpdateForm.Meta):
        model = HeadTeacherUser