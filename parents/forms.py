from __future__ import annotations

import os
from typing import Optional

from django import forms
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from accounts.models import ParentUser
from apps.corecode.models import Subject
from apps.result.models import ExamWindow
from apps.staffs.models import Staff
from apps.students.models import Student

from .models import (
    MAX_AUDIO_MB,
    MAX_CHAT_UPLOAD_MB,
    MAX_IMAGE_MB,
    MAX_PDF_MB,
    MAX_VOICE_NOTE_MB,
    ParentAnnouncement,
    ParentAnnouncementRecipient,
    ParentChallengeCase,
    ParentChallengeEvidence,
    ParentChatMessage,
    ParentChatParticipant,
    ParentChatRoom,
    ParentComments,
    ParentForum,
    ParentForumReaction,
    ParentForumReply,
    ParentForumReport,
    ParentForumTopic,
    ParentNotification,
    StudentComments,
)
from .services.chat_service import (
    ensure_participant,
    mark_room_read_upto,
    send_chat_message,
)

try:
    from .services.academic_bridge import (
        apply_challenge_route,
        apply_communication_rule_to_room,
    )
except Exception:  # pragma: no cover
    def apply_communication_rule_to_room(room):
        return room

    def apply_challenge_route(case, create_chat_room=True):
        return case

from .utils import (
    available_parents_for_private_chat,
    get_parent_students,
    parent_visible_forums_qs,
    published_windows_for_student,
)

User = get_user_model()


# ============================================================
# FILE / VALIDATION HELPERS
# ============================================================

IMAGE_EXTS = {"jpg", "jpeg", "png", "webp", "gif"}
AUDIO_EXTS = {"mp3", "wav", "m4a", "ogg", "aac"}
PDF_EXTS = {"pdf"}
FILE_EXTS = {"doc", "docx", "xls", "xlsx", "zip", "txt", "csv", "ppt", "pptx"}
ANNOUNCEMENT_EXTS = IMAGE_EXTS | PDF_EXTS | {"doc", "docx"}
ALL_ATTACHMENT_EXTS = IMAGE_EXTS | AUDIO_EXTS | PDF_EXTS | FILE_EXTS

ROUTE_TARGET_ROLE_MAP = {
    ParentChatRoom.RouteTarget.ACADEMIC: ParentChatParticipant.Role.ACADEMIC,
    ParentChatRoom.RouteTarget.CLASS_TEACHER: ParentChatParticipant.Role.CLASS_TEACHER,
    ParentChatRoom.RouteTarget.SUBJECT_TEACHER: ParentChatParticipant.Role.SUBJECT_TEACHER,
    ParentChatRoom.RouteTarget.SUPPORT: ParentChatParticipant.Role.STAFF,
    ParentChatRoom.RouteTarget.ADMIN: ParentChatParticipant.Role.ADMIN,
    ParentChatRoom.RouteTarget.PARENT: ParentChatParticipant.Role.PARENT,
    ParentChatRoom.RouteTarget.SYSTEM: ParentChatParticipant.Role.SYSTEM,
}


def _append_css(field: forms.Field, css_class: str) -> None:
    current = field.widget.attrs.get("class", "")
    field.widget.attrs["class"] = f"{current} {css_class}".strip()



def _ext(filename: str) -> str:
    return os.path.splitext(filename or "")[1].lower().lstrip(".")



def _trim(value) -> str:
    return (value or "").strip()



def _validate_upload(uploaded, max_mb: int, label: str) -> None:
    if not uploaded:
        return
    size_mb = (getattr(uploaded, "size", 0) or 0) / (1024 * 1024)
    if size_mb > max_mb:
        raise ValidationError(f"{label} limezidi ukubwa. Max ni {max_mb}MB.")



def _validate_ext(uploaded, allowed_exts: set[str], label: str) -> None:
    if not uploaded:
        return
    ext = _ext(getattr(uploaded, "name", ""))
    if ext not in allowed_exts:
        raise ValidationError(
            f"{label} lazima iwe ya aina hizi: {', '.join(sorted(allowed_exts))}."
        )



def _validate_upload_with_ext(
    uploaded,
    *,
    max_mb: int,
    allowed_exts: set[str],
    label: str,
):
    if not uploaded:
        return uploaded
    _validate_upload(uploaded, max_mb, label)
    _validate_ext(uploaded, allowed_exts, label)
    return uploaded



def _student_subjects(student: Optional[Student]):
    if not student:
        return Subject.objects.none()

    student_class = getattr(student, "current_class", None)
    if not student_class:
        return Subject.objects.none()

    rel = getattr(student_class, "subjects", None)
    if rel is not None and hasattr(rel, "all"):
        try:
            return rel.all().order_by("name")
        except Exception:
            pass

    return Subject.objects.all().order_by("name")



def _exam_windows_for_student(student: Optional[Student]):
    if not student:
        return ExamWindow.objects.none()
    try:
        qs = published_windows_for_student(student)
        if hasattr(qs, "exists") and qs.exists():
            return qs.order_by("-id")
    except Exception:
        pass
    return ExamWindow.objects.all().order_by("-id")



def _parent_students(parent: Optional[ParentUser]):
    if not parent:
        return Student.objects.none()
    try:
        return get_parent_students(parent)
    except Exception:
        return Student.objects.none()



def _user_for_parent(target_parent: ParentUser, fallback_user=None):
    linked = (
        getattr(target_parent, "user_ptr", None)
        or getattr(target_parent, "customuser_ptr", None)
        or getattr(target_parent, "customuser", None)
    )
    if linked is not None:
        return linked

    model = fallback_user.__class__ if fallback_user is not None else User
    try:
        return model.objects.filter(pk=target_parent.pk).first()
    except Exception:
        return User.objects.filter(pk=target_parent.pk).first()



def _room_role_from_route_target(route_target: str) -> str:
    return ROUTE_TARGET_ROLE_MAP.get(route_target, ParentChatParticipant.Role.STAFF)


# ============================================================
# MULTIPLE FILE SUPPORT
# ============================================================

class MultipleFileInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultipleFileField(forms.FileField):
    widget = MultipleFileInput

    def clean(self, data, initial=None):
        clean_one = super().clean
        if not data:
            return []
        if isinstance(data, (list, tuple)):
            return [clean_one(item, initial) for item in data if item]
        return [clean_one(data, initial)]


# ============================================================
# BASE STYLED FORMS
# ============================================================

class StyledFormMixin:
    def _decorate_fields(self):
        for field in self.fields.values():
            widget = field.widget
            if isinstance(widget, forms.HiddenInput):
                continue
            if isinstance(widget, (forms.Select, forms.SelectMultiple)):
                _append_css(field, "p-select")
            elif isinstance(widget, (forms.CheckboxInput, forms.CheckboxSelectMultiple)):
                _append_css(field, "p-check")
            elif isinstance(widget, forms.FileInput):
                _append_css(field, "p-file")
            else:
                _append_css(field, "p-input")


class BaseStyledModelForm(StyledFormMixin, forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._decorate_fields()


class BaseStyledForm(StyledFormMixin, forms.Form):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._decorate_fields()


class BasePayloadModelForm(BaseStyledModelForm):
    text_field_name: Optional[str] = None
    require_payload = False

    def clean(self):
        cleaned = super().clean()
        if self.require_payload and self.text_field_name and not _trim(
            cleaned.get(self.text_field_name)
        ):
            raise forms.ValidationError("Andika ujumbe kwanza.")
        return cleaned


class ChatAttachmentFormMixin:
    voice_note_field_name = "voice_note"
    image_field_name = "image"
    pdf_field_name = "pdf_file"
    audio_field_name = "audio_file"
    file_field_name = "attachment"
    extra_files_field_name = "extra_attachments"

    def clean_voice_note(self):
        return _validate_upload_with_ext(
            self.cleaned_data.get(self.voice_note_field_name),
            max_mb=MAX_VOICE_NOTE_MB,
            allowed_exts=AUDIO_EXTS,
            label="Voice note",
        )

    def clean_image(self):
        return _validate_upload_with_ext(
            self.cleaned_data.get(self.image_field_name),
            max_mb=MAX_IMAGE_MB,
            allowed_exts=IMAGE_EXTS,
            label="Picha",
        )

    def clean_pdf_file(self):
        return _validate_upload_with_ext(
            self.cleaned_data.get(self.pdf_field_name),
            max_mb=MAX_PDF_MB,
            allowed_exts=PDF_EXTS,
            label="PDF",
        )

    def clean_audio_file(self):
        return _validate_upload_with_ext(
            self.cleaned_data.get(self.audio_field_name),
            max_mb=MAX_AUDIO_MB,
            allowed_exts=AUDIO_EXTS,
            label="Audio",
        )

    def clean_attachment(self):
        return _validate_upload_with_ext(
            self.cleaned_data.get(self.file_field_name),
            max_mb=MAX_CHAT_UPLOAD_MB,
            allowed_exts=ALL_ATTACHMENT_EXTS,
            label="Attachment",
        )

    def clean_extra_attachments(self):
        uploads = self.cleaned_data.get(self.extra_files_field_name) or []
        for uploaded in uploads:
            _validate_upload_with_ext(
                uploaded,
                max_mb=MAX_CHAT_UPLOAD_MB,
                allowed_exts=ALL_ATTACHMENT_EXTS,
                label="Attachment",
            )
        return uploads

    def _has_any_upload(self, cleaned_data: dict) -> bool:
        return any(
            [
                cleaned_data.get(self.voice_note_field_name),
                cleaned_data.get(self.image_field_name),
                cleaned_data.get(self.pdf_field_name),
                cleaned_data.get(self.audio_field_name),
                cleaned_data.get(self.file_field_name),
                bool(cleaned_data.get(self.extra_files_field_name)),
            ]
        )


class ParentBoundStudentContextMixin:
    def _resolve_selected_student(self, student_qs):
        raw_student = (
            self.data.get("student")
            or self.initial.get("student")
            or getattr(self.instance, "student_id", None)
        )
        if raw_student:
            try:
                return student_qs.get(pk=int(raw_student))
            except Exception:
                return None
        if hasattr(student_qs, "count") and student_qs.count() == 1:
            return student_qs.first()
        return None

    def _bind_student_subject_window_fields(self, *, parent=None):
        student_qs = _parent_students(parent)

        if "student" in self.fields:
            self.fields["student"].queryset = student_qs
        if "subject" in self.fields:
            self.fields["subject"].queryset = Subject.objects.none()
        if "exam_window" in self.fields:
            self.fields["exam_window"].queryset = ExamWindow.objects.none()

        selected_student = self._resolve_selected_student(student_qs)
        if selected_student:
            if "subject" in self.fields:
                self.fields["subject"].queryset = _student_subjects(selected_student)
            if "exam_window" in self.fields:
                self.fields["exam_window"].queryset = _exam_windows_for_student(selected_student)

        return student_qs, selected_student


# ============================================================
# LEGACY FORMS
# ============================================================

class ParentCommentsForm(BasePayloadModelForm):
    text_field_name = "comment"
    require_payload = True

    class Meta:
        model = ParentComments
        fields = ["comment", "audio_comment"]
        widgets = {
            "comment": forms.Textarea(
                attrs={"rows": 4, "placeholder": "Andika ujumbe wako kwenda Academic..."}
            ),
        }
        labels = {
            "comment": "Ujumbe kwa Academic",
            "audio_comment": "Sauti (optional)",
        }

    def clean_comment(self):
        return _trim(self.cleaned_data.get("comment"))

    def clean_audio_comment(self):
        return _validate_upload_with_ext(
            self.cleaned_data.get("audio_comment"),
            max_mb=MAX_VOICE_NOTE_MB,
            allowed_exts=AUDIO_EXTS,
            label="Sauti",
        )


class StudentCommentsForm(BasePayloadModelForm):
    text_field_name = "comment"
    require_payload = True

    class Meta:
        model = StudentComments
        fields = ["comment", "audio_comment"]
        widgets = {
            "comment": forms.Textarea(
                attrs={"rows": 4, "placeholder": "Andika ujumbe wako kwenda Class Teacher..."}
            ),
        }
        labels = {
            "comment": "Ujumbe kwa Class Teacher",
            "audio_comment": "Sauti (optional)",
        }

    def clean_comment(self):
        return _trim(self.cleaned_data.get("comment"))

    def clean_audio_comment(self):
        return _validate_upload_with_ext(
            self.cleaned_data.get("audio_comment"),
            max_mb=MAX_VOICE_NOTE_MB,
            allowed_exts=AUDIO_EXTS,
            label="Sauti",
        )


# ============================================================
# CHAT ROOM / ROUTING FORMS
# ============================================================

class ParentSchoolChatRoomOpenForm(
    ParentBoundStudentContextMixin,
    BaseStyledModelForm,
    ChatAttachmentFormMixin,
):
    body = forms.CharField(
        required=False,
        widget=forms.Textarea(
            attrs={
                "rows": 4,
                "placeholder": "Andika ujumbe wako wa kwanza hapa...",
            }
        ),
        label="Ujumbe wa kwanza",
    )
    voice_note = forms.FileField(required=False, label="Voice note")
    image = forms.FileField(required=False, label="Picha")
    pdf_file = forms.FileField(required=False, label="PDF")
    audio_file = forms.FileField(required=False, label="Audio")
    attachment = forms.FileField(required=False, label="Attachment")
    extra_attachments = MultipleFileField(required=False, label="Attachments nyingi")

    class Meta:
        model = ParentChatRoom
        fields = ["title", "student", "subject", "exam_window"]
        widgets = {
            "title": forms.TextInput(
                attrs={"placeholder": "Mfano: Ufafanuzi wa matokeo ya Hisabati"}
            )
        }
        labels = {
            "title": "Kichwa cha mazungumzo",
            "student": "Mwanafunzi",
            "subject": "Somo (optional)",
            "exam_window": "Dirisha la mtihani / matokeo",
        }

    def __init__(self, *args, **kwargs):
        self.parent = kwargs.pop("parent", None)
        self.sender_user = kwargs.pop("sender_user", None)
        super().__init__(*args, **kwargs)
        self.created_notifications: list[ParentNotification] = []
        self._bind_student_subject_window_fields(parent=self.parent)

    def clean_title(self):
        return _trim(self.cleaned_data.get("title"))

    def clean_body(self):
        return _trim(self.cleaned_data.get("body"))

    def _prime_instance_for_validation(self):
        self.instance.parent_owner = self.parent
        self.instance.created_by = self.sender_user
        self.instance.room_type = ParentChatRoom.RoomType.PARENT_SCHOOL_PRIVATE
        self.instance.is_private = True

        if not getattr(self.instance, "route_target", None):
            self.instance.route_target = ParentChatRoom.RouteTarget.ACADEMIC

        title = self.cleaned_data.get("title")
        student = self.cleaned_data.get("student")
        subject = self.cleaned_data.get("subject")
        exam_window = self.cleaned_data.get("exam_window")

        self.instance.title = title
        self.instance.student = student
        self.instance.subject = subject
        self.instance.exam_window = exam_window
        self.instance.student_class = getattr(student, "current_class", None) if student else None

        if exam_window:
            self.instance.session = getattr(exam_window, "session", None)
            self.instance.term = getattr(exam_window, "term", None)
            self.instance.exam = getattr(exam_window, "exam_type", None)
        else:
            self.instance.session = None
            self.instance.term = None
            self.instance.exam = None

    def _post_clean(self):
        if self.parent and self.sender_user:
            self._prime_instance_for_validation()
        super()._post_clean()

    def clean(self):
        cleaned = super().clean()
        student = cleaned.get("student")
        subject = cleaned.get("subject")
        exam_window = cleaned.get("exam_window")

        if not self.parent:
            raise forms.ValidationError("Parent profile haijapatikana.")
        if not self.sender_user:
            raise forms.ValidationError("Sender user haijapatikana.")

        if not _trim(cleaned.get("body")) and not self._has_any_upload(cleaned):
            raise forms.ValidationError("Weka text au attachment angalau moja.")

        if not student:
            self.add_error("student", "Chagua mwanafunzi.")
        elif self.parent and not _parent_students(self.parent).filter(pk=student.pk).exists():
            self.add_error("student", "Mwanafunzi huyu si wa mzazi huyu.")

        if subject and student:
            allowed_ids = set(_student_subjects(student).values_list("id", flat=True))
            if subject.id not in allowed_ids:
                self.add_error("subject", "Somo hili halihusiani na mwanafunzi huyu.")

        if exam_window and student:
            allowed_window_ids = set(_exam_windows_for_student(student).values_list("id", flat=True))
            if exam_window.id not in allowed_window_ids:
                self.add_error("exam_window", "Dirisha hili halihusiani na mwanafunzi huyu.")

        return cleaned

    def save(self, commit=True):
        if not self.parent:
            raise ValueError("parent inahitajika.")
        if not self.sender_user:
            raise ValueError("sender_user inahitajika.")

        student = self.cleaned_data.get("student")
        subject = self.cleaned_data.get("subject")
        exam_window = self.cleaned_data.get("exam_window")

        with transaction.atomic():
            room = ParentChatRoom.objects.filter(
                room_type=ParentChatRoom.RoomType.PARENT_SCHOOL_PRIVATE,
                parent_owner=self.parent,
                student=student,
                subject=subject,
                exam_window=exam_window,
                is_deleted=False,
            ).first()

            if room is None:
                room = super().save(commit=False)
                room.parent_owner = self.parent
                room.created_by = self.sender_user
                room.room_type = ParentChatRoom.RoomType.PARENT_SCHOOL_PRIVATE
                room.is_private = True
                room.route_target = room.route_target or ParentChatRoom.RouteTarget.ACADEMIC
            else:
                room.status = ParentChatRoom.Status.ACTIVE
                room.is_deleted = False
                room.deleted_at = None

            room.title = self.cleaned_data.get("title") or room.title
            room.student = student
            room.subject = subject
            room.exam_window = exam_window
            room.student_class = getattr(student, "current_class", None) if student else None

            if exam_window:
                room.session = getattr(exam_window, "session", None)
                room.term = getattr(exam_window, "term", None)
                room.exam = getattr(exam_window, "exam_type", None)
            else:
                room.session = None
                room.term = None
                room.exam = None

            room.save()
            room = apply_communication_rule_to_room(room)

            parent_participant = ensure_participant(
                room=room,
                user=self.sender_user,
                parent=self.parent,
                role=ParentChatParticipant.Role.PARENT,
                can_send=True,
                can_upload=True,
            )

            if room.assigned_staff:
                ensure_participant(
                    room=room,
                    staff=room.assigned_staff,
                    role=_room_role_from_route_target(room.route_target),
                    can_send=True,
                    can_upload=True,
                )

            result = send_chat_message(
                room=room,
                sender_participant=parent_participant,
                body=self.cleaned_data.get("body"),
                cleaned_data=self.cleaned_data,
                uploaded_by=self.sender_user,
                reply_to=None,
                client_uid="",
            )
            self.created_notifications = result.notifications
            return room, result.message


class ParentParentPrivateChatOpenForm(BaseStyledModelForm, ChatAttachmentFormMixin):
    target_parent = forms.ModelChoiceField(
        queryset=ParentUser.objects.none(),
        label="Mzazi unayetaka kuongea naye",
    )
    student = forms.ModelChoiceField(
        queryset=Student.objects.none(),
        required=False,
        label="Mwanafunzi (optional)",
    )
    body = forms.CharField(
        required=False,
        widget=forms.Textarea(
            attrs={"rows": 4, "placeholder": "Andika ujumbe wa kwanza..."}
        ),
        label="Ujumbe wa kwanza",
    )
    voice_note = forms.FileField(required=False, label="Voice note")
    image = forms.FileField(required=False, label="Picha")
    pdf_file = forms.FileField(required=False, label="PDF")
    audio_file = forms.FileField(required=False, label="Audio")
    attachment = forms.FileField(required=False, label="Attachment")
    extra_attachments = MultipleFileField(required=False, label="Attachments nyingi")

    class Meta:
        model = ParentChatRoom
        fields = ["title", "student"]
        widgets = {
            "title": forms.TextInput(
                attrs={"placeholder": "Mfano: Mazungumzo binafsi ya wazazi"}
            )
        }
        labels = {
            "title": "Kichwa cha mazungumzo",
            "student": "Mwanafunzi (optional)",
        }

    def __init__(self, *args, **kwargs):
        self.parent = kwargs.pop("parent", None)
        self.sender_user = kwargs.pop("sender_user", None)
        super().__init__(*args, **kwargs)
        self.created_notifications: list[ParentNotification] = []

        student_qs = _parent_students(self.parent)
        self.fields["student"].queryset = student_qs

        raw_student = (
            self.data.get("student")
            or self.initial.get("student")
            or getattr(self.instance, "student_id", None)
        )
        selected_student = None
        if raw_student:
            try:
                selected_student = student_qs.get(pk=int(raw_student))
            except Exception:
                selected_student = None
        elif hasattr(student_qs, "count") and student_qs.count() == 1:
            selected_student = student_qs.first()

        self.fields["target_parent"].queryset = (
            available_parents_for_private_chat(self.parent, student=selected_student)
            if self.parent else ParentUser.objects.none()
        )

    def clean_title(self):
        return _trim(self.cleaned_data.get("title"))

    def clean_body(self):
        return _trim(self.cleaned_data.get("body"))

    def _prime_instance_for_validation(self):
        self.instance.parent_owner = self.parent
        self.instance.created_by = self.sender_user
        self.instance.room_type = ParentChatRoom.RoomType.PARENT_PARENT_PRIVATE
        self.instance.route_target = ParentChatRoom.RouteTarget.PARENT
        self.instance.is_private = True

        title = self.cleaned_data.get("title")
        student = self.cleaned_data.get("student")
        target_parent = self.cleaned_data.get("target_parent")

        self.instance.title = title
        self.instance.student = student
        self.instance.student_class = getattr(student, "current_class", None) if student else None
        self.instance.metadata = {
            **(self.instance.metadata or {}),
            "target_parent_id": getattr(target_parent, "id", None),
        }

    def _post_clean(self):
        if self.parent and self.sender_user:
            self._prime_instance_for_validation()
        super()._post_clean()

    def clean(self):
        cleaned = super().clean()
        student = cleaned.get("student")
        target_parent = cleaned.get("target_parent")

        if not self.parent:
            raise forms.ValidationError("Parent profile haijapatikana.")
        if not self.sender_user:
            raise forms.ValidationError("Sender user haijapatikana.")

        if not _trim(cleaned.get("body")) and not self._has_any_upload(cleaned):
            raise forms.ValidationError("Weka text au attachment angalau moja.")

        if self.parent and target_parent and target_parent.pk == self.parent.pk:
            self.add_error("target_parent", "Huwezi kujichagua mwenyewe.")

        if student and self.parent and not _parent_students(self.parent).filter(pk=student.pk).exists():
            self.add_error("student", "Mwanafunzi huyu si wa mzazi huyu.")

        return cleaned

    def save(self, commit=True):
        if not self.parent:
            raise ValueError("parent inahitajika.")
        if not self.sender_user:
            raise ValueError("sender_user inahitajika.")

        target_parent = self.cleaned_data["target_parent"]
        target_user = _user_for_parent(target_parent, fallback_user=self.sender_user)
        if not target_user:
            raise ValidationError("Imeshindikana kumpata user wa target parent.")

        student = self.cleaned_data.get("student")

        with transaction.atomic():
            room_qs = (
                ParentChatRoom.objects.filter(
                    room_type=ParentChatRoom.RoomType.PARENT_PARENT_PRIVATE,
                    is_deleted=False,
                    participants__parent=self.parent,
                )
                .filter(participants__parent=target_parent)
                .distinct()
            )

            if student is not None:
                room = room_qs.filter(Q(student=student) | Q(student__isnull=True)).first()
            else:
                room = room_qs.first()

            if room is None:
                room = super().save(commit=False)
                room.parent_owner = self.parent
                room.created_by = self.sender_user
                room.room_type = ParentChatRoom.RoomType.PARENT_PARENT_PRIVATE
                room.route_target = ParentChatRoom.RouteTarget.PARENT
                room.is_private = True
            else:
                room.status = ParentChatRoom.Status.ACTIVE
                room.is_deleted = False
                room.deleted_at = None

            room.title = self.cleaned_data.get("title") or room.title
            room.student = student
            room.student_class = getattr(student, "current_class", None) if student else None
            room.metadata = {
                **(room.metadata or {}),
                "target_parent_id": target_parent.id,
            }
            room.save()

            sender_participant = ensure_participant(
                room=room,
                user=self.sender_user,
                parent=self.parent,
                role=ParentChatParticipant.Role.PARENT,
                can_send=True,
                can_upload=True,
            )
            ensure_participant(
                room=room,
                user=target_user,
                parent=target_parent,
                role=ParentChatParticipant.Role.PARENT,
                can_send=True,
                can_upload=True,
            )

            result = send_chat_message(
                room=room,
                sender_participant=sender_participant,
                body=self.cleaned_data.get("body"),
                cleaned_data=self.cleaned_data,
                uploaded_by=self.sender_user,
                reply_to=None,
                client_uid="",
            )
            self.created_notifications = result.notifications
            return room, result.message


class ParentChatMessageSendForm(BaseStyledForm, ChatAttachmentFormMixin):
    body = forms.CharField(
        required=False,
        widget=forms.Textarea(
            attrs={
                "rows": 3,
                "placeholder": "Andika ujumbe hapa...",
                "autocomplete": "off",
            }
        ),
        label="Ujumbe",
    )
    voice_note = forms.FileField(required=False, label="Voice note")
    image = forms.FileField(required=False, label="Picha")
    pdf_file = forms.FileField(required=False, label="PDF")
    audio_file = forms.FileField(required=False, label="Audio")
    attachment = forms.FileField(required=False, label="Attachment")
    extra_attachments = MultipleFileField(required=False, label="Attachments nyingi")
    reply_to_id = forms.IntegerField(required=False, widget=forms.HiddenInput)
    client_uid = forms.CharField(required=False, widget=forms.HiddenInput)
    is_internal_note = forms.BooleanField(required=False, widget=forms.HiddenInput)

    def __init__(self, *args, **kwargs):
        self.room = kwargs.pop("room", None)
        self.sender_participant = kwargs.pop("sender_participant", None)
        self.sender_user = kwargs.pop("sender_user", None)
        super().__init__(*args, **kwargs)
        self.created_notifications: list[ParentNotification] = []
        self.sent_message: Optional[ParentChatMessage] = None

    def clean_body(self):
        return _trim(self.cleaned_data.get("body"))

    def clean_reply_to_id(self):
        raw = self.cleaned_data.get("reply_to_id")
        if raw in (None, ""):
            return None
        try:
            return int(raw)
        except Exception as exc:
            raise ValidationError("reply_to_id si sahihi.") from exc

    def clean(self):
        cleaned = super().clean()

        if not self.room:
            raise forms.ValidationError("Room haijapatikana.")
        if not self.sender_participant:
            raise forms.ValidationError("Participant haijapatikana.")
        if not self.sender_user:
            raise forms.ValidationError("Sender user haijapatikana.")

        if not _trim(cleaned.get("body")) and not self._has_any_upload(cleaned):
            raise forms.ValidationError("Weka text au attachment angalau moja.")

        reply_to_id = cleaned.get("reply_to_id")
        if reply_to_id:
            exists = ParentChatMessage.objects.filter(
                pk=reply_to_id,
                room=self.room,
                is_deleted=False,
            ).exists()
            if not exists:
                self.add_error("reply_to_id", "Reply target haipo kwenye room hii.")

        return cleaned

    def save(self):
        if not self.room or not self.sender_participant or not self.sender_user:
            raise ValueError("room, sender_participant na sender_user vinahitajika.")

        reply_to = None
        reply_to_id = self.cleaned_data.get("reply_to_id")
        if reply_to_id:
            reply_to = ParentChatMessage.objects.filter(
                pk=reply_to_id,
                room=self.room,
                is_deleted=False,
            ).first()

        result = send_chat_message(
            room=self.room,
            sender_participant=self.sender_participant,
            body=self.cleaned_data.get("body"),
            cleaned_data=self.cleaned_data,
            uploaded_by=self.sender_user,
            reply_to=reply_to,
            client_uid=self.cleaned_data.get("client_uid") or "",
        )
        self.created_notifications = result.notifications
        self.sent_message = result.message
        return result.message


class ParentChatMarkReadForm(BaseStyledForm):
    message_id = forms.IntegerField(widget=forms.HiddenInput)

    def __init__(self, *args, **kwargs):
        self.room = kwargs.pop("room", None)
        self.participant = kwargs.pop("participant", None)
        super().__init__(*args, **kwargs)
        self.result = None

    def clean_message_id(self):
        raw = self.cleaned_data.get("message_id")
        if not self.room:
            raise ValidationError("Room haijapatikana.")
        message = ParentChatMessage.objects.filter(
            pk=raw,
            room=self.room,
            is_deleted=False,
        ).first()
        if not message:
            raise ValidationError("Message haipo kwenye room hii.")
        return message.id

    def save(self):
        if not self.room or not self.participant:
            raise ValueError("room na participant vinahitajika.")

        message = ParentChatMessage.objects.get(pk=self.cleaned_data["message_id"])
        self.result = mark_room_read_upto(
            participant=self.participant,
            room=self.room,
            message=message,
        )
        return self.result


# ============================================================
# CHALLENGE FORMS
# ============================================================

class ParentChallengeCaseForm(
    ParentBoundStudentContextMixin,
    BaseStyledModelForm,
):
    evidence_files = MultipleFileField(required=False, label="Ushahidi")

    class Meta:
        model = ParentChallengeCase
        fields = [
            "student",
            "subject",
            "exam_window",
            "challenge_type",
            "severity",
            "title",
            "description",
            "requested_action",
        ]
        widgets = {
            "title": forms.TextInput(attrs={"placeholder": "Mfano: Ninaomba ufafanuzi wa alama"}),
            "description": forms.Textarea(attrs={"rows": 5, "placeholder": "Eleza tatizo kwa undani..."}),
            "requested_action": forms.Textarea(attrs={"rows": 3, "placeholder": "Unaomba shule ifanye nini?"}),
        }
        labels = {
            "student": "Mwanafunzi",
            "subject": "Somo (optional)",
            "exam_window": "Dirisha la mtihani / matokeo",
            "challenge_type": "Aina ya challenge",
            "severity": "Uzito wa challenge",
            "title": "Kichwa",
            "description": "Maelezo",
            "requested_action": "Unachoomba kifanyike",
        }

    def __init__(self, *args, **kwargs):
        self.parent = kwargs.pop("parent", None)
        self.opened_by = kwargs.pop("opened_by", None)
        super().__init__(*args, **kwargs)
        self._bind_student_subject_window_fields(parent=self.parent)

    def clean_title(self):
        value = _trim(self.cleaned_data.get("title"))
        if not value:
            raise ValidationError("Kichwa kinahitajika.")
        return value

    def clean_description(self):
        value = _trim(self.cleaned_data.get("description"))
        if not value:
            raise ValidationError("Maelezo ya challenge yanahitajika.")
        return value

    def clean_requested_action(self):
        return _trim(self.cleaned_data.get("requested_action"))

    def clean_evidence_files(self):
        uploads = self.cleaned_data.get("evidence_files") or []
        for uploaded in uploads:
            _validate_upload_with_ext(
                uploaded,
                max_mb=MAX_CHAT_UPLOAD_MB,
                allowed_exts=ALL_ATTACHMENT_EXTS,
                label="Ushahidi",
            )
        return uploads

    def clean(self):
        cleaned = super().clean()
        student = cleaned.get("student")
        subject = cleaned.get("subject")
        exam_window = cleaned.get("exam_window")
        challenge_type = cleaned.get("challenge_type")

        if not self.parent:
            raise forms.ValidationError("Parent profile haijapatikana.")

        if not student:
            self.add_error("student", "Chagua mwanafunzi.")
        elif not _parent_students(self.parent).filter(pk=student.pk).exists():
            self.add_error("student", "Mwanafunzi huyu si wa mzazi huyu.")

        if subject and student:
            allowed_ids = set(_student_subjects(student).values_list("id", flat=True))
            if subject.id not in allowed_ids:
                self.add_error("subject", "Somo hili halihusiani na mwanafunzi huyu.")

        if exam_window and student:
            allowed_window_ids = set(_exam_windows_for_student(student).values_list("id", flat=True))
            if exam_window.id not in allowed_window_ids:
                self.add_error("exam_window", "Dirisha hili halihusiani na mwanafunzi huyu.")

        subject_required_types = {
            ParentChallengeCase.ChallengeType.MARK_DISPUTE,
            ParentChallengeCase.ChallengeType.RESULT_EXPLANATION,
            ParentChallengeCase.ChallengeType.GRADING_ISSUE,
        }
        if challenge_type in subject_required_types and not subject:
            self.add_error("subject", "Challenge hii inahitaji subject.")

        return cleaned

    def save(self, commit=True):
        if not self.parent:
            raise ValueError("parent inahitajika.")

        with transaction.atomic():
            case = super().save(commit=False)
            case.parent = self.parent
            if self.opened_by is not None:
                case.opened_by = self.opened_by
            case.status = case.status or ParentChallengeCase.Status.OPEN
            case.student_class = getattr(case.student, "current_class", None) if case.student else None

            if case.exam_window:
                case.session = getattr(case.exam_window, "session", None)
                case.term = getattr(case.exam_window, "term", None)
                case.exam = getattr(case.exam_window, "exam_type", None)

            if commit:
                case.save()

                for uploaded in self.cleaned_data.get("evidence_files") or []:
                    ParentChallengeEvidence.objects.create(
                        case=case,
                        file=uploaded,
                        original_name=getattr(uploaded, "name", ""),
                        uploaded_by=self.opened_by,
                    )

                case = apply_challenge_route(case, create_chat_room=True)

            return case


# ============================================================
# FORUM FORMS
# ============================================================

class ParentForumTopicForm(BaseStyledModelForm):
    class Meta:
        model = ParentForumTopic
        fields = ["forum", "title", "body", "image"]
        widgets = {
            "title": forms.TextInput(attrs={"placeholder": "Kichwa cha topic (optional)"}),
            "body": forms.Textarea(attrs={"rows": 5, "placeholder": "Andika topic yako hapa..."}),
        }
        labels = {
            "forum": "Forum",
            "title": "Kichwa",
            "body": "Maudhui",
            "image": "Picha (optional)",
        }

    def __init__(self, *args, **kwargs):
        self.parent = kwargs.pop("parent", None)
        self.created_by = kwargs.pop("created_by", None)
        super().__init__(*args, **kwargs)
        self.fields["forum"].queryset = (
            parent_visible_forums_qs(self.parent)
            if self.parent else ParentForum.objects.none()
        )

    def clean_title(self):
        return _trim(self.cleaned_data.get("title"))

    def clean_body(self):
        return _trim(self.cleaned_data.get("body"))

    def clean_image(self):
        return _validate_upload_with_ext(
            self.cleaned_data.get("image"),
            max_mb=MAX_IMAGE_MB,
            allowed_exts=IMAGE_EXTS,
            label="Picha",
        )

    def clean(self):
        cleaned = super().clean()
        forum = cleaned.get("forum")
        body = cleaned.get("body")
        image = cleaned.get("image")

        if not self.parent:
            raise forms.ValidationError("Parent profile haijapatikana.")

        if not forum:
            self.add_error("forum", "Chagua forum.")
        else:
            if not getattr(forum, "is_active", False) or getattr(forum, "is_archived", False):
                self.add_error("forum", "Forum hii haipokei topics kwa sasa.")
            if not getattr(forum, "allow_parent_topics", True):
                self.add_error("forum", "Forum hii hairuhusu wazazi kuanzisha topic mpya.")

        if not body and not image:
            raise forms.ValidationError("Weka maandishi au picha angalau moja.")

        return cleaned

    def save(self, commit=True):
        if not self.parent:
            raise ValueError("parent inahitajika.")
        topic = super().save(commit=False)
        topic.created_by_parent = self.parent
        if self.created_by is not None:
            topic.created_by = self.created_by
        if commit:
            topic.save()
        return topic


class ParentForumReplyForm(BaseStyledModelForm):
    class Meta:
        model = ParentForumReply
        fields = ["body", "image"]
        widgets = {
            "body": forms.Textarea(attrs={"rows": 3, "placeholder": "Andika reply yako..."}),
        }
        labels = {
            "body": "Reply",
            "image": "Picha (optional)",
        }

    def __init__(self, *args, **kwargs):
        self.parent = kwargs.pop("parent", None)
        self.sender = kwargs.pop("sender", None)
        self.topic = kwargs.pop("topic", None)
        super().__init__(*args, **kwargs)

    def clean_body(self):
        return _trim(self.cleaned_data.get("body"))

    def clean_image(self):
        return _validate_upload_with_ext(
            self.cleaned_data.get("image"),
            max_mb=MAX_IMAGE_MB,
            allowed_exts=IMAGE_EXTS,
            label="Picha",
        )

    def clean(self):
        cleaned = super().clean()
        body = cleaned.get("body")
        image = cleaned.get("image")

        if not self.parent:
            raise forms.ValidationError("Parent profile haijapatikana.")
        if not self.topic:
            raise forms.ValidationError("Topic haijapatikana.")

        forum = getattr(self.topic, "forum", None)
        if forum is None or not getattr(forum, "is_active", False) or getattr(forum, "is_archived", False):
            raise forms.ValidationError("Forum hii haipokei replies kwa sasa.")
        if not getattr(forum, "allow_parent_replies", True):
            raise forms.ValidationError("Forum hii hairuhusu wazazi kujibu kwa sasa.")
        if getattr(self.topic, "is_hidden", False):
            raise forms.ValidationError("Topic hii imefichwa.")
        if getattr(self.topic, "is_deleted", False):
            raise forms.ValidationError("Topic hii imeondolewa.")

        if not body and not image:
            raise forms.ValidationError("Weka maandishi au picha angalau moja.")

        return cleaned

    def save(self, commit=True):
        if not self.parent or not self.topic:
            raise ValueError("parent na topic vinahitajika.")
        reply = super().save(commit=False)
        reply.topic = self.topic
        reply.sender_parent = self.parent
        reply.sender = self.sender
        reply.sender_role = ParentForumReply.SenderRole.PARENT
        if commit:
            reply.save()
        return reply


class ParentForumReportForm(BaseStyledModelForm):
    class Meta:
        model = ParentForumReport
        fields = ["reason", "note"]
        widgets = {
            "note": forms.Textarea(attrs={"rows": 4, "placeholder": "Eleza sababu ya kuripoti..."}),
        }
        labels = {
            "reason": "Sababu",
            "note": "Maelezo",
        }

    def __init__(self, *args, **kwargs):
        self.parent = kwargs.pop("parent", None)
        self.topic = kwargs.pop("topic", None)
        self.reply = kwargs.pop("reply", None)
        super().__init__(*args, **kwargs)

    def clean_note(self):
        return _trim(self.cleaned_data.get("note"))

    def clean(self):
        cleaned = super().clean()
        if not self.parent:
            raise forms.ValidationError("Parent profile haijapatikana.")
        if bool(self.topic) == bool(self.reply):
            raise forms.ValidationError("Report lazima ihusishwe na topic moja au reply moja tu.")
        return cleaned

    def save(self, commit=True):
        if not self.parent:
            raise ValueError("parent inahitajika.")
        report = super().save(commit=False)
        report.reported_by = self.parent
        report.topic = self.topic
        report.reply = self.reply
        if commit:
            report.save()
        return report


class ParentForumReactionForm(BaseStyledForm):
    reaction_type = forms.ChoiceField(
        choices=ParentForumReaction.ReactionType.choices,
        label="Reaction",
    )

    def __init__(self, *args, **kwargs):
        self.parent = kwargs.pop("parent", None)
        self.topic = kwargs.pop("topic", None)
        self.reply = kwargs.pop("reply", None)
        super().__init__(*args, **kwargs)

    def clean(self):
        cleaned = super().clean()
        if not self.parent:
            raise forms.ValidationError("Parent profile haijapatikana.")
        if bool(self.topic) == bool(self.reply):
            raise forms.ValidationError("Reaction lazima ihusishwe na topic moja au reply moja tu.")
        return cleaned

    def save(self):
        if not self.parent:
            raise ValueError("parent inahitajika.")

        defaults = {"reaction_type": self.cleaned_data["reaction_type"]}
        if self.topic is not None:
            reaction, _ = ParentForumReaction.objects.update_or_create(
                reacted_by=self.parent,
                topic=self.topic,
                defaults=defaults,
            )
            return reaction

        reaction, _ = ParentForumReaction.objects.update_or_create(
            reacted_by=self.parent,
            reply=self.reply,
            defaults=defaults,
        )
        return reaction


# ============================================================
# ANNOUNCEMENT FORMS (STAFF-SIDE / INTERNAL)
# ============================================================

class ParentAnnouncementForm(BaseStyledModelForm):
    class Meta:
        model = ParentAnnouncement
        fields = [
            "scope_type",
            "title",
            "body",
            "attachment",
            "student_class",
            "subject",
            "student",
            "target_parent",
            "exam_window",
            "pinned",
            "is_active",
            "publish_from",
            "publish_to",
        ]
        widgets = {
            "title": forms.TextInput(attrs={"placeholder": "Kichwa cha tangazo"}),
            "body": forms.Textarea(attrs={"rows": 5, "placeholder": "Andika tangazo hapa..."}),
            "publish_from": forms.DateTimeInput(attrs={"type": "datetime-local"}),
            "publish_to": forms.DateTimeInput(attrs={"type": "datetime-local"}),
        }

    def clean_title(self):
        value = _trim(self.cleaned_data.get("title"))
        if not value:
            raise ValidationError("Kichwa cha tangazo kinahitajika.")
        return value

    def clean_body(self):
        value = _trim(self.cleaned_data.get("body"))
        if not value:
            raise ValidationError("Body ya tangazo inahitajika.")
        return value

    def clean_attachment(self):
        return _validate_upload_with_ext(
            self.cleaned_data.get("attachment"),
            max_mb=MAX_CHAT_UPLOAD_MB,
            allowed_exts=ANNOUNCEMENT_EXTS,
            label="Attachment",
        )

    def clean(self):
        cleaned = super().clean()
        publish_from = cleaned.get("publish_from")
        publish_to = cleaned.get("publish_to")
        scope_type = cleaned.get("scope_type")
        student_class = cleaned.get("student_class")
        subject = cleaned.get("subject")
        student = cleaned.get("student")
        target_parent = cleaned.get("target_parent")

        if publish_from and publish_to and publish_to < publish_from:
            self.add_error("publish_to", "Publish to haiwezi kuwa kabla ya publish from.")

        if scope_type == ParentAnnouncement.ScopeType.CLASS and not student_class:
            self.add_error("student_class", "Tangazo la class lazima lichague darasa.")

        if scope_type == ParentAnnouncement.ScopeType.SUBJECT_CLASS:
            if not student_class:
                self.add_error("student_class", "Tangazo la subject_class lazima lichague darasa.")
            if not subject:
                self.add_error("subject", "Tangazo la subject_class lazima lichague somo.")

        if scope_type == ParentAnnouncement.ScopeType.SINGLE_STUDENT_PARENT and not student:
            self.add_error("student", "Tangazo la single_student_parent lazima lichague mwanafunzi.")

        if scope_type == ParentAnnouncement.ScopeType.SINGLE_PARENT and not target_parent:
            self.add_error("target_parent", "Tangazo la single_parent lazima lichague mzazi.")

        return cleaned


class ParentAnnouncementRecipientBulkForm(BaseStyledForm):
    announcement = forms.ModelChoiceField(
        queryset=ParentAnnouncement.objects.all().order_by("-id"),
        label="Tangazo",
    )
    parents = forms.ModelMultipleChoiceField(
        queryset=ParentUser.objects.all().order_by("id"),
        label="Wazazi",
    )

    def save(self):
        announcement = self.cleaned_data["announcement"]
        parents = self.cleaned_data["parents"]
        created = []
        for parent in parents:
            obj, _ = ParentAnnouncementRecipient.objects.get_or_create(
                announcement=announcement,
                parent=parent,
                defaults={"delivered_at": timezone.now()},
            )
            created.append(obj)
        return created
