from __future__ import annotations

import os
import uuid
from typing import Optional

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import FileExtensionValidator
from django.db import models
from django.db.models import Q
from django.utils import timezone

from accounts.models import ParentUser
from apps.corecode.models import (
    AcademicSession,
    AcademicTerm,
    ExamType,
    StudentClass,
    Subject,
)
from apps.result.models import ExamWindow
from apps.staffs.models import Staff
from apps.students.models import Student


# ============================================================
# FILE LIMITS / EXTENSIONS
# ============================================================

MAX_CHAT_UPLOAD_MB = 20
MAX_VOICE_NOTE_MB = 15
MAX_IMAGE_MB = 10
MAX_AUDIO_MB = 20
MAX_PDF_MB = 20

IMAGE_EXTS = {"jpg", "jpeg", "png", "webp", "gif"}
AUDIO_EXTS = {"mp3", "wav", "m4a", "ogg", "aac"}
PDF_EXTS = {"pdf"}
FILE_EXTS = {"doc", "docx", "xls", "xlsx", "zip", "txt", "csv", "ppt", "pptx"}

CHAT_ALLOWED_EXTS = IMAGE_EXTS | AUDIO_EXTS | PDF_EXTS | FILE_EXTS
CHALLENGE_ALLOWED_EXTS = CHAT_ALLOWED_EXTS
ANNOUNCEMENT_ALLOWED_EXTS = IMAGE_EXTS | PDF_EXTS | {"doc", "docx"}
FORUM_ALLOWED_IMAGE_EXTS = IMAGE_EXTS


# ============================================================
# HELPERS
# ============================================================


def _trim(value) -> str:
    return (value or "").strip()



def _ext(filename: str) -> str:
    return os.path.splitext(filename or "")[1].lower().lstrip(".")



def _student_class_of(student: Optional[Student]):
    return getattr(student, "current_class", None) if student else None



def _validate_size(uploaded, max_mb: int, label: str):
    if not uploaded:
        return
    size_bytes = getattr(uploaded, "size", 0) or 0
    size_mb = size_bytes / (1024 * 1024)
    if size_mb > max_mb:
        raise ValidationError(f"{label} limezidi ukubwa. Max ni {max_mb}MB.")



def _dated_upload_path(prefix: str, filename: str) -> str:
    return f"{prefix}/{timezone.now():%Y/%m/%d}/{uuid.uuid4()}_{filename}"



def _chat_attachment_path(instance, filename: str) -> str:
    kind = getattr(instance, "kind", "file") or "file"
    return _dated_upload_path(f"parents/chat/{kind}", filename)



def _challenge_evidence_path(instance, filename: str) -> str:
    return _dated_upload_path("parents/challenges/evidence", filename)



def _forum_attachment_path(instance, filename: str) -> str:
    return _dated_upload_path("parents/forums", filename)



def _announcement_attachment_path(instance, filename: str) -> str:
    return _dated_upload_path("parents/announcements", filename)



def _non_blank_unique(field_name: str, name: str):
    return models.UniqueConstraint(
        fields=[field_name],
        condition=~Q(**{field_name: ""}),
        name=name,
    )


# ============================================================
# ABSTRACT MODELS
# ============================================================


class TimeStampedModel(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class SoftDeleteModel(models.Model):
    is_deleted = models.BooleanField(default=False)
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        abstract = True

    def soft_delete(self):
        if self.is_deleted:
            return
        self.is_deleted = True
        self.deleted_at = timezone.now()
        self.save(update_fields=["is_deleted", "deleted_at"])


class StudentContextModel(models.Model):
    class Meta:
        abstract = True

    def sync_student_class(self):
        if hasattr(self, "student_class_id") and hasattr(self, "student_id"):
            if not getattr(self, "student_class_id", None) and getattr(self, "student_id", None):
                self.student_class = _student_class_of(self.student)


class WindowContextModel(models.Model):
    class Meta:
        abstract = True

    def sync_exam_window_context(self):
        if not hasattr(self, "exam_window_id") or not getattr(self, "exam_window_id", None):
            return

        if hasattr(self, "session_id") and not getattr(self, "session_id", None):
            self.session = self.exam_window.session
        if hasattr(self, "term_id") and not getattr(self, "term_id", None):
            self.term = self.exam_window.term
        if hasattr(self, "exam_id") and not getattr(self, "exam_id", None):
            self.exam = self.exam_window.exam_type


# ============================================================
# LEGACY MODELS
# ============================================================


class ParentComments(models.Model):
    student = models.ForeignKey(
        Student,
        on_delete=models.CASCADE,
        related_name="parent_academic_comments",
    )
    parent = models.ForeignKey(
        ParentUser,
        on_delete=models.CASCADE,
        related_name="academic_comments",
    )
    session = models.ForeignKey(
        AcademicSession,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
    )
    term = models.ForeignKey(
        AcademicTerm,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
    )
    exam = models.ForeignKey(
        ExamType,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
    )
    comment = models.TextField(blank=True, null=True)
    audio_comment = models.FileField(
        upload_to="parent_audio_comments/",
        null=True,
        blank=True,
    )
    mark_comment = models.BooleanField(default=False)
    date_commented = models.DateTimeField(auto_now_add=True)
    date_updated_comments = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-date_commented", "-id"]

    def __str__(self):
        exam_name = getattr(self.exam, "name", "Academic")
        return f"{self.parent} → Academic • {self.student} • {exam_name}"


class StudentComments(models.Model):
    student = models.ForeignKey(
        Student,
        on_delete=models.CASCADE,
        related_name="parent_class_teacher_comments",
    )
    parent = models.ForeignKey(
        ParentUser,
        on_delete=models.CASCADE,
        related_name="class_teacher_comments",
    )
    comment = models.TextField(blank=True, null=True)
    audio_comment = models.FileField(
        upload_to="student_audio_comments/",
        null=True,
        blank=True,
    )
    mark_student_comment = models.BooleanField(default=False)
    date_commented = models.DateTimeField(auto_now_add=True)
    date_updated_comments = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-date_commented", "-id"]

    def __str__(self):
        return f"{self.parent} → Class Teacher • {self.student}"


# ============================================================
# CHAT
# ============================================================


class ParentChatRoom(TimeStampedModel, SoftDeleteModel, StudentContextModel, WindowContextModel):
    class RoomType(models.TextChoices):
        PARENT_SCHOOL_PRIVATE = "parent_school_private", "Parent ↔ School Private"
        PARENT_PARENT_PRIVATE = "parent_parent_private", "Parent ↔ Parent Private"
        CHALLENGE = "challenge", "Challenge Room"
        SUPPORT = "support", "Support Room"
        CLASS_GROUP = "class_group", "Class Group"
        SUBJECT_GROUP = "subject_group", "Subject Group"
        ANNOUNCEMENT_REPLY = "announcement_reply", "Announcement Reply"

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        MUTED = "muted", "Muted"
        ARCHIVED = "archived", "Archived"
        CLOSED = "closed", "Closed"

    class RouteTarget(models.TextChoices):
        ACADEMIC = "academic", "Academic"
        CLASS_TEACHER = "class_teacher", "Class Teacher"
        SUBJECT_TEACHER = "subject_teacher", "Subject Teacher"
        SUPPORT = "support", "Support"
        ADMIN = "admin", "Admin"
        PARENT = "parent", "Parent"
        SYSTEM = "system", "System"

    title = models.CharField(max_length=255, blank=True)
    room_type = models.CharField(
        max_length=30,
        choices=RoomType.choices,
        default=RoomType.PARENT_SCHOOL_PRIVATE,
    )
    status = models.CharField(
        max_length=12,
        choices=Status.choices,
        default=Status.ACTIVE,
    )
    route_target = models.CharField(
        max_length=20,
        choices=RouteTarget.choices,
        default=RouteTarget.ACADEMIC,
    )
    room_key = models.CharField(
        max_length=120,
        blank=True,
        db_index=True,
        help_text="Stable key used to prevent duplicate rooms.",
    )

    student = models.ForeignKey(
        Student,
        on_delete=models.CASCADE,
        related_name="parent_chat_rooms",
        null=True,
        blank=True,
    )
    parent_owner = models.ForeignKey(
        ParentUser,
        on_delete=models.SET_NULL,
        related_name="owned_chat_rooms",
        null=True,
        blank=True,
    )
    student_class = models.ForeignKey(
        StudentClass,
        on_delete=models.SET_NULL,
        related_name="parent_chat_rooms",
        null=True,
        blank=True,
    )
    subject = models.ForeignKey(
        Subject,
        on_delete=models.SET_NULL,
        related_name="parent_chat_rooms",
        null=True,
        blank=True,
    )
    exam_window = models.ForeignKey(
        ExamWindow,
        on_delete=models.SET_NULL,
        related_name="parent_chat_rooms",
        null=True,
        blank=True,
    )
    session = models.ForeignKey(
        AcademicSession,
        on_delete=models.SET_NULL,
        related_name="parent_chat_rooms",
        null=True,
        blank=True,
    )
    term = models.ForeignKey(
        AcademicTerm,
        on_delete=models.SET_NULL,
        related_name="parent_chat_rooms",
        null=True,
        blank=True,
    )
    exam = models.ForeignKey(
        ExamType,
        on_delete=models.SET_NULL,
        related_name="parent_chat_rooms",
        null=True,
        blank=True,
    )

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="created_parent_chat_rooms",
        null=True,
        blank=True,
    )
    assigned_staff = models.ForeignKey(
        Staff,
        on_delete=models.SET_NULL,
        related_name="assigned_parent_chat_rooms",
        null=True,
        blank=True,
    )
    escalated_staff = models.ForeignKey(
        Staff,
        on_delete=models.SET_NULL,
        related_name="escalated_parent_chat_rooms",
        null=True,
        blank=True,
    )

    source_app = models.CharField(max_length=50, blank=True)
    source_model = models.CharField(max_length=100, blank=True)
    source_pk = models.PositiveBigIntegerField(null=True, blank=True)
    metadata = models.JSONField(default=dict, blank=True)

    is_private = models.BooleanField(default=True)
    allow_text = models.BooleanField(default=True)
    allow_voice_notes = models.BooleanField(default=True)
    allow_images = models.BooleanField(default=True)
    allow_audio = models.BooleanField(default=True)
    allow_pdf = models.BooleanField(default=True)
    allow_other_files = models.BooleanField(default=True)

    participant_count = models.PositiveIntegerField(default=0)
    last_message = models.ForeignKey(
        "ParentChatMessage",
        on_delete=models.SET_NULL,
        related_name="+",
        null=True,
        blank=True,
    )
    last_message_text = models.TextField(blank=True)
    last_message_sender_role = models.CharField(max_length=20, blank=True)
    last_message_at = models.DateTimeField(default=timezone.now)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-last_message_at", "-id"]
        indexes = [
            models.Index(fields=["room_type", "status"]),
            models.Index(fields=["route_target", "status"]),
            models.Index(fields=["parent_owner", "status"]),
            models.Index(fields=["student", "status"]),
            models.Index(fields=["student_class", "status"]),
            models.Index(fields=["assigned_staff", "status"]),
            models.Index(fields=["last_message_at"]),
            models.Index(fields=["room_key"]),
        ]
        constraints = [
            _non_blank_unique("room_key", "unique_non_blank_parent_chat_room_key"),
        ]

    def __str__(self):
        return self.title or f"{self.get_room_type_display()} #{self.pk}"

    @property
    def ws_group_name(self) -> str:
        return f"parent_chat_room_{self.pk}"

    def clean(self):
        if self.room_type == self.RoomType.PARENT_PARENT_PRIVATE:
            self.is_private = True
            self.route_target = self.RouteTarget.PARENT

        if self.room_type in {self.RoomType.CLASS_GROUP, self.RoomType.SUBJECT_GROUP}:
            self.is_private = False

        if self.room_type in {
            self.RoomType.PARENT_SCHOOL_PRIVATE,
            self.RoomType.CHALLENGE,
            self.RoomType.ANNOUNCEMENT_REPLY,
        } and not self.parent_owner_id:
            raise ValidationError({"parent_owner": "Room hii lazima iwe na parent owner."})

        if self.room_type == self.RoomType.SUBJECT_GROUP and not self.subject_id:
            raise ValidationError({"subject": "Subject group room lazima iwe na subject."})

        if self.room_type == self.RoomType.CLASS_GROUP and not self.student_class_id:
            raise ValidationError({"student_class": "Class group room lazima iwe na class."})

        if self.status == self.Status.CLOSED and not self.closed_at:
            self.closed_at = timezone.now()

    def touch_last_message(self, message: "ParentChatMessage"):
        preview = _trim(message.body)
        if not preview and message.attachments.exists():
            first_attachment = message.attachments.order_by("created_at", "id").first()
            preview = f"[{first_attachment.get_kind_display()}]" if first_attachment else "[Attachment]"

        self.last_message = message
        self.last_message_text = (preview or "")[:500]
        self.last_message_sender_role = message.sender_role or ""
        self.last_message_at = message.created_at or timezone.now()
        self.save(
            update_fields=[
                "last_message",
                "last_message_text",
                "last_message_sender_role",
                "last_message_at",
                "updated_at",
            ]
        )

    def _build_room_key(self) -> str:
        if self.source_app and self.source_model and self.source_pk:
            return f"src-{self.source_app}-{self.source_model}-{self.source_pk}"

        if self.room_type == self.RoomType.PARENT_PARENT_PRIVATE:
            ids = sorted(
                [self.parent_owner_id or 0, int((self.metadata or {}).get("target_parent_id") or 0)]
            )
            if ids[0] and ids[1]:
                return f"pp-{ids[0]}-{ids[1]}-{self.student_id or 0}"
            return f"pp-{uuid.uuid4().hex[:20]}"

        if (
            self.room_type == self.RoomType.PARENT_SCHOOL_PRIVATE
            and self.student_id
            and self.parent_owner_id
        ):
            return (
                f"ps-{self.parent_owner_id}-{self.student_id}-"
                f"{self.subject_id or 0}-{self.exam_window_id or 0}"
            )

        return uuid.uuid4().hex

    def save(self, *args, **kwargs):
        self.sync_student_class()
        self.sync_exam_window_context()
        if not self.room_key:
            self.room_key = self._build_room_key()
        self.full_clean()
        super().save(*args, **kwargs)


class ParentChatParticipant(TimeStampedModel):
    class Role(models.TextChoices):
        PARENT = "parent", "Parent"
        ACADEMIC = "academic", "Academic"
        CLASS_TEACHER = "class_teacher", "Class Teacher"
        SUBJECT_TEACHER = "subject_teacher", "Subject Teacher"
        STAFF = "staff", "Staff"
        ADMIN = "admin", "Admin"
        MODERATOR = "moderator", "Moderator"
        SYSTEM = "system", "System"

    room = models.ForeignKey(
        ParentChatRoom,
        on_delete=models.CASCADE,
        related_name="participants",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="parent_chat_participations",
        null=True,
        blank=True,
    )
    parent = models.ForeignKey(
        ParentUser,
        on_delete=models.CASCADE,
        related_name="chat_participations",
        null=True,
        blank=True,
    )
    staff = models.ForeignKey(
        Staff,
        on_delete=models.CASCADE,
        related_name="parent_chat_participations",
        null=True,
        blank=True,
    )
    role = models.CharField(max_length=20, choices=Role.choices)

    joined_at = models.DateTimeField(default=timezone.now)
    left_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    can_send = models.BooleanField(default=True)
    can_upload = models.BooleanField(default=True)
    can_moderate = models.BooleanField(default=False)
    is_muted = models.BooleanField(default=False)
    muted_until = models.DateTimeField(null=True, blank=True)
    pinned_at = models.DateTimeField(null=True, blank=True)
    archived_at = models.DateTimeField(null=True, blank=True)

    last_seen_at = models.DateTimeField(null=True, blank=True)
    last_delivered_at = models.DateTimeField(null=True, blank=True)
    last_read_at = models.DateTimeField(null=True, blank=True)
    last_notified_at = models.DateTimeField(null=True, blank=True)

    last_delivered_message = models.ForeignKey(
        "ParentChatMessage",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    last_read_message = models.ForeignKey(
        "ParentChatMessage",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    last_notified_message = models.ForeignKey(
        "ParentChatMessage",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )

    unread_count = models.PositiveIntegerField(default=0)
    unread_mentions_count = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["room_id", "joined_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["room", "user"],
                condition=Q(user__isnull=False),
                name="unique_parent_chat_participant_room_user",
            ),
            models.UniqueConstraint(
                fields=["room", "parent"],
                condition=Q(parent__isnull=False),
                name="unique_parent_chat_participant_room_parent",
            ),
            models.UniqueConstraint(
                fields=["room", "staff"],
                condition=Q(staff__isnull=False),
                name="unique_parent_chat_participant_room_staff",
            ),
        ]
        indexes = [
            models.Index(fields=["room", "is_active"]),
            models.Index(fields=["parent", "is_active"]),
            models.Index(fields=["staff", "is_active"]),
            models.Index(fields=["role"]),
            models.Index(fields=["last_read_at"]),
            models.Index(fields=["unread_count"]),
        ]

    def __str__(self):
        identity = self.parent or self.staff or self.user
        return f"{self.room_id} • {identity} • {self.role}"

    @property
    def ws_user_group(self) -> str:
        if self.user_id:
            return f"parent_user_{self.user_id}"
        if self.parent_id:
            return f"parent_profile_{self.parent_id}"
        if self.staff_id:
            return f"parent_staff_{self.staff_id}"
        return f"parent_participant_{self.pk}"

    @property
    def is_archived(self) -> bool:
        return bool(self.archived_at)

    def clean(self):
        has_user = bool(self.user_id)
        has_parent = bool(self.parent_id)
        has_staff = bool(self.staff_id)
        identity_count = sum([has_user, has_parent, has_staff])

        if identity_count == 0:
            raise ValidationError("Participant lazima awe na user au parent au staff.")

        if has_parent and has_staff:
            raise ValidationError("Participant hawezi kuwa parent na staff kwa wakati mmoja.")

        if identity_count > 2:
            raise ValidationError("Participant identity imewekwa vibaya.")

    def mark_delivered(self, message: Optional["ParentChatMessage"] = None):
        now = timezone.now()
        self.last_seen_at = now
        self.last_delivered_at = now
        if message is not None:
            self.last_delivered_message = message
        self.save(
            update_fields=[
                "last_seen_at",
                "last_delivered_at",
                "last_delivered_message",
                "updated_at",
            ]
        )

    def mark_read(self, message: Optional["ParentChatMessage"] = None, clear_unread: bool = True):
        now = timezone.now()
        self.last_seen_at = now
        self.last_read_at = now
        if message is not None:
            self.last_read_message = message
        if clear_unread:
            self.unread_count = 0
            self.unread_mentions_count = 0
        self.save(
            update_fields=[
                "last_seen_at",
                "last_read_at",
                "last_read_message",
                "unread_count",
                "unread_mentions_count",
                "updated_at",
            ]
        )

    def increment_unread(self, step: int = 1):
        self.unread_count = max(0, (self.unread_count or 0) + max(0, step))
        self.save(update_fields=["unread_count", "updated_at"])

    def clear_unread(self):
        if not (self.unread_count or self.unread_mentions_count):
            return
        self.unread_count = 0
        self.unread_mentions_count = 0
        self.save(update_fields=["unread_count", "unread_mentions_count", "updated_at"])


class ParentChatMessage(TimeStampedModel, SoftDeleteModel):
    class SenderRole(models.TextChoices):
        PARENT = "parent", "Parent"
        ACADEMIC = "academic", "Academic"
        CLASS_TEACHER = "class_teacher", "Class Teacher"
        SUBJECT_TEACHER = "subject_teacher", "Subject Teacher"
        STAFF = "staff", "Staff"
        ADMIN = "admin", "Admin"
        MODERATOR = "moderator", "Moderator"
        SYSTEM = "system", "System"

    class MessageType(models.TextChoices):
        TEXT = "text", "Text"
        VOICE_NOTE = "voice_note", "Voice Note"
        IMAGE = "image", "Image"
        PDF = "pdf", "PDF"
        AUDIO = "audio", "Audio"
        FILE = "file", "File"
        MIXED = "mixed", "Mixed"
        SYSTEM = "system", "System"

    room = models.ForeignKey(
        ParentChatRoom,
        on_delete=models.CASCADE,
        related_name="messages",
    )
    sender_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="parent_chat_messages_sent",
    )
    sender_parent = models.ForeignKey(
        ParentUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="chat_messages_sent",
    )
    sender_staff = models.ForeignKey(
        Staff,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="parent_chat_messages_sent",
    )
    sender_role = models.CharField(max_length=20, choices=SenderRole.choices)
    message_type = models.CharField(
        max_length=20,
        choices=MessageType.choices,
        default=MessageType.TEXT,
    )

    body = models.TextField(blank=True)
    reply_to = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="replies",
    )
    client_uid = models.CharField(
        max_length=80,
        blank=True,
        db_index=True,
        help_text="Client-generated id for websocket deduplication.",
    )
    metadata = models.JSONField(default=dict, blank=True)

    is_internal_note = models.BooleanField(default=False)
    is_system_message = models.BooleanField(default=False)
    delivered_to_room_at = models.DateTimeField(default=timezone.now)
    delivered_count_cache = models.PositiveIntegerField(default=0)
    seen_count_cache = models.PositiveIntegerField(default=0)
    edited_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [
            models.Index(fields=["room", "created_at"]),
            models.Index(fields=["sender_role"]),
            models.Index(fields=["message_type"]),
            models.Index(fields=["client_uid"]),
            models.Index(fields=["is_deleted"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["room", "client_uid"],
                condition=~Q(client_uid=""),
                name="unique_parent_chat_message_client_uid_per_room",
            )
        ]

    def __str__(self):
        return f"{self.room_id} • {self.sender_role} • {self.message_type}"

    @property
    def has_payload(self) -> bool:
        has_body = bool(_trim(self.body))
        has_existing_attachments = bool(self.pk and self.attachments.exists())
        return has_body or has_existing_attachments

    @property
    def sender_identity_id(self):
        return self.sender_parent_id or self.sender_staff_id or self.sender_user_id

    def clean(self):
        sender_count = sum(
            [bool(self.sender_user_id), bool(self.sender_parent_id), bool(self.sender_staff_id)]
        )
        if self.sender_role != self.SenderRole.SYSTEM and sender_count == 0:
            raise ValidationError("Message lazima iwe na sender.")

        if self.sender_parent_id and self.sender_staff_id:
            raise ValidationError("Message haiwezi kuwa ya parent na staff kwa wakati mmoja.")

        if self.reply_to_id and self.room_id and self.reply_to.room_id != self.room_id:
            raise ValidationError({"reply_to": "Reply target si ya room hii."})

        if self.message_type == self.MessageType.SYSTEM:
            self.is_system_message = True

        if self.message_type == self.MessageType.TEXT and not self.has_payload:
            raise ValidationError("Message lazima iwe na body au attachment.")

    def refresh_receipt_counters(self):
        receipts = self.receipts.filter(is_sender=False)
        self.delivered_count_cache = receipts.filter(delivered_at__isnull=False).count()
        self.seen_count_cache = receipts.filter(seen_at__isnull=False).count()
        self.save(update_fields=["delivered_count_cache", "seen_count_cache", "updated_at"])

    def is_seen_by_all_other_active_participants(self) -> bool:
        receiver_count = self.room.participants.filter(is_active=True).exclude(
            Q(parent_id=self.sender_parent_id)
            | Q(staff_id=self.sender_staff_id)
            | Q(user_id=self.sender_user_id)
        ).count()
        return receiver_count > 0 and self.seen_count_cache >= receiver_count

    def save(self, *args, **kwargs):
        self.full_clean()
        is_create = self.pk is None
        super().save(*args, **kwargs)
        if is_create:
            ParentChatRoom.objects.filter(pk=self.room_id).update(last_message_at=timezone.now())


class ParentChatMessageAttachment(TimeStampedModel):
    class Kind(models.TextChoices):
        VOICE_NOTE = "voice_note", "Voice Note"
        IMAGE = "image", "Image"
        PDF = "pdf", "PDF"
        AUDIO = "audio", "Audio"
        FILE = "file", "File"

    message = models.ForeignKey(
        ParentChatMessage,
        on_delete=models.CASCADE,
        related_name="attachments",
    )
    kind = models.CharField(max_length=20, choices=Kind.choices, default=Kind.FILE)
    file = models.FileField(
        upload_to=_chat_attachment_path,
        validators=[FileExtensionValidator(allowed_extensions=sorted(CHAT_ALLOWED_EXTS))],
    )

    original_name = models.CharField(max_length=255, blank=True)
    mime_type = models.CharField(max_length=120, blank=True)
    size_bytes = models.BigIntegerField(default=0)
    duration_seconds = models.PositiveIntegerField(null=True, blank=True)
    width = models.PositiveIntegerField(null=True, blank=True)
    height = models.PositiveIntegerField(null=True, blank=True)
    checksum = models.CharField(max_length=128, blank=True)

    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="parent_chat_attachments_uploaded",
    )

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [
            models.Index(fields=["message", "kind"]),
            models.Index(fields=["kind"]),
        ]

    def __str__(self):
        return f"{self.message_id} • {self.kind}"

    def clean(self):
        if not self.file:
            raise ValidationError({"file": "Attachment file inahitajika."})

        ext = _ext(getattr(self.file, "name", ""))
        self.original_name = self.original_name or os.path.basename(getattr(self.file, "name", ""))

        if self.kind == self.Kind.VOICE_NOTE:
            if ext not in AUDIO_EXTS:
                raise ValidationError({"file": "Voice note lazima iwe audio file."})
            _validate_size(self.file, MAX_VOICE_NOTE_MB, "Voice note")
        elif self.kind == self.Kind.IMAGE:
            if ext not in IMAGE_EXTS:
                raise ValidationError({"file": "Image lazima iwe jpg/png/webp/gif."})
            _validate_size(self.file, MAX_IMAGE_MB, "Picha")
        elif self.kind == self.Kind.PDF:
            if ext not in PDF_EXTS:
                raise ValidationError({"file": "PDF pekee inaruhusiwa hapa."})
            _validate_size(self.file, MAX_PDF_MB, "PDF")
        elif self.kind == self.Kind.AUDIO:
            if ext not in AUDIO_EXTS:
                raise ValidationError({"file": "Audio attachment lazima iwe mp3/wav/m4a/ogg/aac."})
            _validate_size(self.file, MAX_AUDIO_MB, "Audio")
        else:
            _validate_size(self.file, MAX_CHAT_UPLOAD_MB, "Attachment")

    def save(self, *args, **kwargs):
        self.size_bytes = getattr(self.file, "size", 0) or self.size_bytes
        self.full_clean()
        super().save(*args, **kwargs)


class ParentChatMessageReceipt(TimeStampedModel):
    message = models.ForeignKey(
        ParentChatMessage,
        on_delete=models.CASCADE,
        related_name="receipts",
    )
    participant = models.ForeignKey(
        ParentChatParticipant,
        on_delete=models.CASCADE,
        related_name="message_receipts",
    )
    is_sender = models.BooleanField(default=False)
    delivered_at = models.DateTimeField(null=True, blank=True)
    seen_at = models.DateTimeField(null=True, blank=True)
    notified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-updated_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["message", "participant"],
                name="unique_parent_chat_message_receipt",
            )
        ]
        indexes = [
            models.Index(fields=["participant", "delivered_at"]),
            models.Index(fields=["participant", "seen_at"]),
            models.Index(fields=["message", "delivered_at"]),
            models.Index(fields=["message", "seen_at"]),
        ]

    def __str__(self):
        return f"receipt:{self.message_id}:{self.participant_id}"

    def mark_delivered(self):
        if self.delivered_at:
            return
        self.delivered_at = timezone.now()
        self.save(update_fields=["delivered_at", "updated_at"])

    def mark_seen(self):
        now = timezone.now()
        changed = False
        if not self.delivered_at:
            self.delivered_at = now
            changed = True
        if not self.seen_at:
            self.seen_at = now
            changed = True
        if changed:
            self.save(update_fields=["delivered_at", "seen_at", "updated_at"])


class ParentChatMessageRead(TimeStampedModel):
    message = models.ForeignKey(
        ParentChatMessage,
        on_delete=models.CASCADE,
        related_name="read_receipts",
    )
    participant = models.ForeignKey(
        ParentChatParticipant,
        on_delete=models.CASCADE,
        related_name="read_receipts",
    )
    read_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-read_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["message", "participant"],
                name="unique_parent_chat_message_read_receipt",
            )
        ]
        indexes = [
            models.Index(fields=["participant", "read_at"]),
            models.Index(fields=["message", "read_at"]),
        ]

    def __str__(self):
        return f"{self.participant_id} read {self.message_id}"


class ParentChatBlock(TimeStampedModel):
    room = models.ForeignKey(
        ParentChatRoom,
        on_delete=models.CASCADE,
        related_name="blocks",
    )
    blocked_by = models.ForeignKey(
        ParentUser,
        on_delete=models.CASCADE,
        related_name="parent_chat_blocks_made",
    )
    blocked_parent = models.ForeignKey(
        ParentUser,
        on_delete=models.CASCADE,
        related_name="parent_chat_blocks_received",
    )
    reason = models.CharField(max_length=255, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["room", "blocked_by", "blocked_parent"],
                name="unique_parent_chat_block_per_room",
            )
        ]

    def clean(self):
        if self.blocked_by_id == self.blocked_parent_id:
            raise ValidationError("Mzazi hawezi kujiblock mwenyewe.")


# ============================================================
# CHALLENGES
# ============================================================


class ParentChallengeCase(TimeStampedModel, SoftDeleteModel, StudentContextModel, WindowContextModel):
    class ChallengeType(models.TextChoices):
        MARK_DISPUTE = "mark_dispute", "Mark Dispute"
        RESULT_EXPLANATION = "result_explanation", "Result Explanation"
        GRADING_ISSUE = "grading_issue", "Grading Issue"
        TEACHER_CONDUCT = "teacher_conduct", "Teacher Conduct"
        CLASS_TEACHER_REPORT = "class_teacher_report", "Class Teacher Report Issue"
        ATTENDANCE_ISSUE = "attendance_issue", "Attendance Issue"
        OTHER = "other", "Other"

    class Severity(models.TextChoices):
        LOW = "low", "Low"
        NORMAL = "normal", "Normal"
        HIGH = "high", "High"
        URGENT = "urgent", "Urgent"

    class Status(models.TextChoices):
        OPEN = "open", "Open"
        UNDER_REVIEW = "under_review", "Under Review"
        AWAITING_SCHOOL = "awaiting_school", "Awaiting School"
        AWAITING_PARENT = "awaiting_parent", "Awaiting Parent"
        RESOLVED = "resolved", "Resolved"
        DISMISSED = "dismissed", "Dismissed"
        ESCALATED = "escalated", "Escalated"
        CLOSED = "closed", "Closed"

    chat_room = models.OneToOneField(
        ParentChatRoom,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="challenge_case",
    )
    parent = models.ForeignKey(
        ParentUser,
        on_delete=models.CASCADE,
        related_name="challenge_cases",
    )
    student = models.ForeignKey(
        Student,
        on_delete=models.CASCADE,
        related_name="challenge_cases",
    )
    student_class = models.ForeignKey(
        StudentClass,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="challenge_cases",
    )
    exam_window = models.ForeignKey(
        ExamWindow,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="challenge_cases",
    )
    session = models.ForeignKey(
        AcademicSession,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="challenge_cases",
    )
    term = models.ForeignKey(
        AcademicTerm,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="challenge_cases",
    )
    exam = models.ForeignKey(
        ExamType,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="challenge_cases",
    )
    subject = models.ForeignKey(
        Subject,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="challenge_cases",
    )

    challenge_type = models.CharField(
        max_length=30,
        choices=ChallengeType.choices,
        default=ChallengeType.OTHER,
    )
    severity = models.CharField(
        max_length=10,
        choices=Severity.choices,
        default=Severity.NORMAL,
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.OPEN,
    )

    title = models.CharField(max_length=255)
    description = models.TextField()
    requested_action = models.TextField(blank=True)
    metadata = models.JSONField(default=dict, blank=True)

    opened_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="opened_parent_challenges",
    )
    assigned_staff = models.ForeignKey(
        Staff,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_parent_challenges",
    )
    escalated_to = models.ForeignKey(
        Staff,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="escalated_parent_challenges",
    )
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="resolved_parent_challenges",
    )

    resolution_note = models.TextField(blank=True)
    opened_at = models.DateTimeField(default=timezone.now)
    resolved_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-opened_at", "-id"]
        indexes = [
            models.Index(fields=["parent", "status"]),
            models.Index(fields=["student", "status"]),
            models.Index(fields=["subject", "status"]),
            models.Index(fields=["assigned_staff", "status"]),
            models.Index(fields=["challenge_type", "status"]),
        ]

    def __str__(self):
        return f"{self.student} • {self.title}"

    def clean(self):
        if self.challenge_type in {
            self.ChallengeType.MARK_DISPUTE,
            self.ChallengeType.RESULT_EXPLANATION,
            self.ChallengeType.GRADING_ISSUE,
        } and not self.subject_id:
            raise ValidationError({"subject": "Challenge hii inahitaji subject."})

    def save(self, *args, **kwargs):
        self.sync_student_class()
        self.sync_exam_window_context()

        if self.status == self.Status.RESOLVED and not self.resolved_at:
            self.resolved_at = timezone.now()
        if self.status == self.Status.CLOSED and not self.closed_at:
            self.closed_at = timezone.now()

        self.full_clean()
        super().save(*args, **kwargs)


class ParentChallengeEvidence(TimeStampedModel):
    case = models.ForeignKey(
        ParentChallengeCase,
        on_delete=models.CASCADE,
        related_name="evidence_files",
    )
    file = models.FileField(
        upload_to=_challenge_evidence_path,
        validators=[FileExtensionValidator(allowed_extensions=sorted(CHALLENGE_ALLOWED_EXTS))],
    )
    original_name = models.CharField(max_length=255, blank=True)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="parent_challenge_evidence_uploaded",
    )
    size_bytes = models.BigIntegerField(default=0)

    class Meta:
        ordering = ["created_at", "id"]

    def clean(self):
        _validate_size(self.file, MAX_CHAT_UPLOAD_MB, "Ushahidi")

    def save(self, *args, **kwargs):
        self.original_name = self.original_name or os.path.basename(getattr(self.file, "name", ""))
        self.size_bytes = getattr(self.file, "size", 0) or 0
        self.full_clean()
        super().save(*args, **kwargs)


class ParentChallengeEvent(TimeStampedModel):
    class Action(models.TextChoices):
        CREATED = "created", "Created"
        STATUS_CHANGED = "status_changed", "Status Changed"
        ASSIGNED = "assigned", "Assigned"
        REASSIGNED = "reassigned", "Reassigned"
        ESCALATED = "escalated", "Escalated"
        REPLIED = "replied", "Replied"
        RESOLVED = "resolved", "Resolved"
        CLOSED = "closed", "Closed"
        REOPENED = "reopened", "Reopened"

    challenge_case = models.ForeignKey(
        ParentChallengeCase,
        on_delete=models.CASCADE,
        related_name="events",
    )
    action = models.CharField(max_length=20, choices=Action.choices)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="parent_challenge_events",
    )
    note = models.TextField(blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    visible_to_parent = models.BooleanField(default=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [
            models.Index(fields=["challenge_case", "created_at"]),
            models.Index(fields=["action"]),
        ]

    def __str__(self):
        return f"{self.challenge_case_id} • {self.action}"


# ============================================================
# FORUMS
# ============================================================


class ParentForum(TimeStampedModel, SoftDeleteModel, WindowContextModel):
    class ForumType(models.TextChoices):
        CLASS = "class", "Class Forum"
        SUBJECT = "subject", "Subject Forum"
        ANNOUNCEMENT_REPLY = "announcement_reply", "Announcement Reply Forum"
        SUPPORT = "support", "Support Forum"

    academic_forum = models.OneToOneField(
        "academic.AcademicParentForum",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="runtime_forum",
    )

    student_class = models.ForeignKey(
        StudentClass,
        on_delete=models.CASCADE,
        related_name="parent_forums",
        null=True,
        blank=True,
    )
    subject = models.ForeignKey(
        Subject,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="parent_forums",
    )
    session = models.ForeignKey(
        AcademicSession,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="parent_forums",
    )
    term = models.ForeignKey(
        AcademicTerm,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="parent_forums",
    )
    exam = models.ForeignKey(
        ExamType,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="parent_forums",
    )
    exam_window = models.ForeignKey(
        ExamWindow,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="parent_forums",
    )

    forum_type = models.CharField(
        max_length=24,
        choices=ForumType.choices,
        default=ForumType.CLASS,
    )
    title = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    moderated_by = models.ForeignKey(
        Staff,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="moderated_parent_forums",
    )

    allow_parent_topics = models.BooleanField(default=True)
    allow_parent_replies = models.BooleanField(default=True)
    allow_teacher_reply = models.BooleanField(default=True)

    is_active = models.BooleanField(default=True)
    is_archived = models.BooleanField(default=False)

    class Meta:
        ordering = ["student_class__name", "subject__name", "-id"]
        indexes = [
            models.Index(fields=["forum_type", "is_active"]),
            models.Index(fields=["student_class", "is_active"]),
            models.Index(fields=["subject", "is_active"]),
            models.Index(fields=["exam_window"]),
        ]

    def __str__(self):
        if self.title:
            return self.title
        if self.forum_type == self.ForumType.SUBJECT and self.subject:
            return f"{self.student_class} • {self.subject}"
        return f"{self.student_class or 'General'} • Parent Forum"

    def clean(self):
        if self.forum_type == self.ForumType.SUBJECT and not self.subject_id:
            raise ValidationError({"subject": "Subject forum lazima iwe na subject."})
        if self.forum_type == self.ForumType.CLASS and self.subject_id:
            raise ValidationError({"subject": "Class forum isiwe na subject."})

    def save(self, *args, **kwargs):
        self.sync_exam_window_context()
        self.full_clean()
        super().save(*args, **kwargs)


class ParentForumTopic(TimeStampedModel, SoftDeleteModel):
    forum = models.ForeignKey(
        ParentForum,
        on_delete=models.CASCADE,
        related_name="topics",
    )
    created_by_parent = models.ForeignKey(
        ParentUser,
        on_delete=models.CASCADE,
        related_name="forum_topics",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_parent_forum_topics",
    )
    created_by_staff = models.ForeignKey(
        Staff,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_parent_forum_topics_as_staff",
    )

    title = models.CharField(max_length=255, blank=True)
    body = models.TextField(blank=True)
    image = models.ImageField(
        upload_to=_forum_attachment_path,
        null=True,
        blank=True,
    )

    is_active = models.BooleanField(default=True)
    is_hidden = models.BooleanField(default=False)
    is_pinned = models.BooleanField(default=False)
    comments_count = models.PositiveIntegerField(default=0)
    last_activity_at = models.DateTimeField(default=timezone.now)
    likes_count = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-is_pinned", "-last_activity_at", "-id"]
        indexes = [
            models.Index(fields=["forum", "is_active"]),
            models.Index(fields=["created_by_parent"]),
            models.Index(fields=["last_activity_at"]),
            models.Index(fields=["is_deleted"]),
            models.Index(fields=["is_hidden"]),
            models.Index(fields=["is_pinned"]),
        ]

    def __str__(self):
        if self.title:
            return self.title
        preview = _trim(self.body)
        if preview:
            return preview[:80]
        return f"Topic #{self.pk} - {self.created_by_parent}"

    def refresh_likes_count(self):
        total = self.likes.count()
        type(self).objects.filter(pk=self.pk).update(likes_count=total)
        self.likes_count = total
        return total

    def refresh_comments_count(self):
        total = self.replies.filter(is_deleted=False, is_hidden=False).count()
        type(self).objects.filter(pk=self.pk).update(comments_count=total)
        self.comments_count = total
        return total

    def clean(self):
        if not _trim(self.body) and not self.image:
            raise ValidationError("Post lazima iwe na maandishi au picha.")

    def save(self, *args, **kwargs):
        if not self.last_activity_at:
            self.last_activity_at = timezone.now()
        self.full_clean()
        super().save(*args, **kwargs)


class ParentForumReply(TimeStampedModel, SoftDeleteModel):
    class SenderRole(models.TextChoices):
        PARENT = "parent", "Parent"
        TEACHER = "teacher", "Teacher"
        CLASS_TEACHER = "class_teacher", "Class Teacher"
        SUBJECT_TEACHER = "subject_teacher", "Subject Teacher"
        ACADEMIC = "academic", "Academic"
        ADMIN = "admin", "Admin"

    topic = models.ForeignKey(
        ParentForumTopic,
        on_delete=models.CASCADE,
        related_name="replies",
    )
    sender = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="parent_forum_replies",
    )
    sender_parent = models.ForeignKey(
        ParentUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="forum_replies",
    )
    sender_staff = models.ForeignKey(
        Staff,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="forum_replies_as_staff",
    )
    sender_role = models.CharField(max_length=20, choices=SenderRole.choices)

    body = models.TextField(blank=True)
    image = models.ImageField(
        upload_to=_forum_attachment_path,
        null=True,
        blank=True,
    )

    is_hidden = models.BooleanField(default=False)
    edited_at = models.DateTimeField(null=True, blank=True)
    likes_count = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [
            models.Index(fields=["topic", "created_at"]),
            models.Index(fields=["sender_role"]),
            models.Index(fields=["is_hidden"]),
        ]

    def __str__(self):
        return f"Reply #{self.pk} on topic {self.topic_id}"

    def refresh_likes_count(self):
        total = self.likes.count()
        type(self).objects.filter(pk=self.pk).update(likes_count=total)
        self.likes_count = total
        return total

    def clean(self):
        sender_count = sum(
            [bool(self.sender_id), bool(self.sender_parent_id), bool(self.sender_staff_id)]
        )
        if sender_count == 0:
            raise ValidationError("Reply lazima iwe na sender.")
        if self.sender_parent_id and self.sender_staff_id:
            raise ValidationError("Reply haiwezi kuwa ya parent na staff kwa wakati mmoja.")
        if not _trim(self.body) and not self.image:
            raise ValidationError("Comment lazima iwe na maandishi au picha.")

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)
        ParentForumTopic.objects.filter(pk=self.topic_id).update(
            last_activity_at=timezone.now(),
            comments_count=ParentForumReply.objects.filter(
                topic_id=self.topic_id,
                is_deleted=False,
                is_hidden=False,
            ).count(),
        )


class ParentForumReaction(TimeStampedModel):
    class ReactionType(models.TextChoices):
        LIKE = "like", "Like"
        SUPPORT = "support", "Support"
        AGREE = "agree", "Agree"

    reacted_by = models.ForeignKey(
        ParentUser,
        on_delete=models.CASCADE,
        related_name="forum_reactions",
    )
    topic = models.ForeignKey(
        ParentForumTopic,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="likes",
    )
    reply = models.ForeignKey(
        ParentForumReply,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="likes",
    )
    reaction_type = models.CharField(
        max_length=12,
        choices=ReactionType.choices,
        default=ReactionType.LIKE,
    )

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["reacted_by", "topic"],
                condition=Q(topic__isnull=False),
                name="unique_parent_forum_reaction_topic",
            ),
            models.UniqueConstraint(
                fields=["reacted_by", "reply"],
                condition=Q(reply__isnull=False),
                name="unique_parent_forum_reaction_reply",
            ),
        ]
        indexes = [
            models.Index(fields=["topic", "reaction_type"]),
            models.Index(fields=["reply", "reaction_type"]),
        ]

    def __str__(self):
        target = f"topic:{self.topic_id}" if self.topic_id else f"reply:{self.reply_id}"
        return f"{self.reacted_by} • {self.reaction_type} • {target}"

    def clean(self):
        if bool(self.topic_id) == bool(self.reply_id):
            raise ValidationError("Reaction lazima ihusishwe na topic moja au reply moja tu.")

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)
        if self.topic_id:
            self.topic.refresh_likes_count()
        if self.reply_id:
            self.reply.refresh_likes_count()

    def delete(self, *args, **kwargs):
        topic = self.topic if self.topic_id else None
        reply = self.reply if self.reply_id else None
        super().delete(*args, **kwargs)
        if topic:
            topic.refresh_likes_count()
        if reply:
            reply.refresh_likes_count()


class ParentForumReport(TimeStampedModel):
    class Reason(models.TextChoices):
        SPAM = "spam", "Spam"
        ABUSE = "abuse", "Abusive Content"
        MISLEADING = "misleading", "Misleading Information"
        INAPPROPRIATE = "inappropriate", "Inappropriate Content"
        OTHER = "other", "Other"

    class ReviewStatus(models.TextChoices):
        OPEN = "open", "Open"
        UNDER_REVIEW = "under_review", "Under Review"
        RESOLVED = "resolved", "Resolved"
        DISMISSED = "dismissed", "Dismissed"

    reported_by = models.ForeignKey(
        ParentUser,
        on_delete=models.CASCADE,
        related_name="forum_reports_made",
    )
    topic = models.ForeignKey(
        ParentForumTopic,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="reports",
    )
    reply = models.ForeignKey(
        ParentForumReply,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="reports",
    )
    reason = models.CharField(max_length=20, choices=Reason.choices, blank=True)
    note = models.TextField(blank=True)
    review_status = models.CharField(
        max_length=20,
        choices=ReviewStatus.choices,
        default=ReviewStatus.OPEN,
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="forum_reports_reviewed",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    resolution_note = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["reported_by", "review_status"]),
            models.Index(fields=["topic", "review_status"]),
            models.Index(fields=["reply", "review_status"]),
        ]

    def __str__(self):
        target = f"topic:{self.topic_id}" if self.topic_id else f"reply:{self.reply_id}"
        return f"{self.reported_by} • {target}"

    def clean(self):
        if bool(self.topic_id) == bool(self.reply_id):
            raise ValidationError("Report lazima ihusishwe na topic moja au reply moja tu.")

    def save(self, *args, **kwargs):
        if self.review_status in {self.ReviewStatus.RESOLVED, self.ReviewStatus.DISMISSED} and not self.reviewed_at:
            self.reviewed_at = timezone.now()
        self.full_clean()
        super().save(*args, **kwargs)


# ============================================================
# ANNOUNCEMENTS
# ============================================================


class ParentAnnouncement(TimeStampedModel, SoftDeleteModel, StudentContextModel, WindowContextModel):
    class ScopeType(models.TextChoices):
        ALL_PARENTS = "all_parents", "All Parents"
        CLASS = "class", "Class"
        SUBJECT_CLASS = "subject_class", "Subject + Class"
        SINGLE_STUDENT_PARENT = "single_student_parent", "Single Student Parent"
        SINGLE_PARENT = "single_parent", "Single Parent"

    academic_announcement = models.OneToOneField(
        "academic.AcademicParentAnnouncement",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="runtime_announcement",
    )

    scope_type = models.CharField(max_length=24, choices=ScopeType.choices)
    title = models.CharField(max_length=255)
    body = models.TextField()
    attachment = models.FileField(
        upload_to=_announcement_attachment_path,
        null=True,
        blank=True,
        validators=[FileExtensionValidator(allowed_extensions=sorted(ANNOUNCEMENT_ALLOWED_EXTS))],
    )

    student_class = models.ForeignKey(
        StudentClass,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="parent_announcements",
    )
    subject = models.ForeignKey(
        Subject,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="parent_announcements",
    )
    student = models.ForeignKey(
        Student,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="parent_announcements",
    )
    target_parent = models.ForeignKey(
        ParentUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="direct_announcements",
    )
    session = models.ForeignKey(
        AcademicSession,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="parent_announcements",
    )
    term = models.ForeignKey(
        AcademicTerm,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="parent_announcements",
    )
    exam = models.ForeignKey(
        ExamType,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="parent_announcements",
    )
    exam_window = models.ForeignKey(
        ExamWindow,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="parent_announcements",
    )

    posted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="posted_parent_announcements",
    )

    pinned = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    publish_from = models.DateTimeField(default=timezone.now)
    publish_to = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-pinned", "-publish_from", "-id"]
        indexes = [
            models.Index(fields=["scope_type", "is_active"]),
            models.Index(fields=["publish_from"]),
            models.Index(fields=["student_class"]),
            models.Index(fields=["subject"]),
            models.Index(fields=["target_parent"]),
            models.Index(fields=["exam_window"]),
        ]

    def __str__(self):
        return self.title

    @property
    def is_published_now(self) -> bool:
        now = timezone.now()
        if not self.is_active:
            return False
        if self.publish_from and self.publish_from > now:
            return False
        if self.publish_to and self.publish_to < now:
            return False
        return True

    def clean(self):
        if self.publish_from and self.publish_to and self.publish_to < self.publish_from:
            raise ValidationError({"publish_to": "Publish to haiwezi kuwa kabla ya publish from."})

        if self.scope_type == self.ScopeType.CLASS and not self.student_class_id:
            raise ValidationError({"student_class": "Class scope announcement inahitaji class."})

        if self.scope_type == self.ScopeType.SUBJECT_CLASS:
            errors = {}
            if not self.student_class_id:
                errors["student_class"] = "Subject+class announcement inahitaji class."
            if not self.subject_id:
                errors["subject"] = "Subject+class announcement inahitaji subject."
            if errors:
                raise ValidationError(errors)

        if self.scope_type == self.ScopeType.SINGLE_STUDENT_PARENT and not self.student_id:
            raise ValidationError({"student": "Single-student-parent announcement inahitaji student."})

        if self.scope_type == self.ScopeType.SINGLE_PARENT and not self.target_parent_id:
            raise ValidationError({"target_parent": "Single-parent announcement inahitaji target_parent."})

        if self.attachment:
            _validate_size(self.attachment, MAX_CHAT_UPLOAD_MB, "Attachment")

    def save(self, *args, **kwargs):
        self.sync_student_class()
        self.sync_exam_window_context()
        self.full_clean()
        super().save(*args, **kwargs)


class ParentAnnouncementRecipient(TimeStampedModel):
    announcement = models.ForeignKey(
        ParentAnnouncement,
        on_delete=models.CASCADE,
        related_name="recipients",
    )
    parent = models.ForeignKey(
        ParentUser,
        on_delete=models.CASCADE,
        related_name="announcement_recipients",
    )
    delivered_at = models.DateTimeField(default=timezone.now)
    is_read = models.BooleanField(default=False)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-delivered_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["announcement", "parent"],
                name="unique_parent_announcement_recipient",
            )
        ]
        indexes = [
            models.Index(fields=["parent", "is_read"]),
            models.Index(fields=["announcement", "is_read"]),
        ]

    def __str__(self):
        return f"{self.parent} ← {self.announcement}"

    def mark_as_read(self):
        if self.is_read:
            return
        self.is_read = True
        self.read_at = timezone.now()
        self.save(update_fields=["is_read", "read_at"])


# ============================================================
# NOTIFICATIONS
# ============================================================


class ParentNotification(TimeStampedModel):
    class Category(models.TextChoices):
        NEW_MESSAGE = "new_message", "New Message"
        MESSAGE_READ = "message_read", "Message Read"
        RESULT_PUBLISHED = "result_published", "Result Published"
        CHALLENGE_UPDATE = "challenge_update", "Challenge Update"
        FORUM_REPLY = "forum_reply", "Forum Reply"
        ANNOUNCEMENT = "announcement", "Announcement"
        SYSTEM = "system", "System"

    class DeliveryState(models.TextChoices):
        PENDING = "pending", "Pending"
        SENT = "sent", "Sent"
        FAILED = "failed", "Failed"
        READ = "read", "Read"

    recipient_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="parent_portal_notifications_as_user",
        related_query_name="parent_portal_notification_as_user",
        null=True,
        blank=True,
    )
    recipient_parent = models.ForeignKey(
        ParentUser,
        on_delete=models.CASCADE,
        related_name="parent_portal_notifications_as_parent",
        related_query_name="parent_portal_notification_as_parent",
        null=True,
        blank=True,
    )
    recipient_staff = models.ForeignKey(
        Staff,
        on_delete=models.CASCADE,
        related_name="parent_portal_notifications_as_staff",
        related_query_name="parent_portal_notification_as_staff",
        null=True,
        blank=True,
    )
    recipient_participant = models.ForeignKey(
        ParentChatParticipant,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="notifications",
    )

    category = models.CharField(max_length=24, choices=Category.choices)
    title = models.CharField(max_length=255)
    body = models.TextField(blank=True)
    action_url = models.CharField(max_length=500, blank=True)
    event_key = models.CharField(max_length=120, blank=True, db_index=True)

    room = models.ForeignKey(
        ParentChatRoom,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="notifications",
    )
    message = models.ForeignKey(
        ParentChatMessage,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="notifications",
    )
    challenge_case = models.ForeignKey(
        ParentChallengeCase,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="notifications",
    )
    announcement = models.ForeignKey(
        ParentAnnouncement,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="notifications",
    )
    forum_topic = models.ForeignKey(
        ParentForumTopic,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="notifications",
    )

    payload = models.JSONField(default=dict, blank=True)
    is_read = models.BooleanField(default=False)
    read_at = models.DateTimeField(null=True, blank=True)
    cleared_from_counter_at = models.DateTimeField(null=True, blank=True)
    pushed_at = models.DateTimeField(null=True, blank=True)
    delivery_state = models.CharField(
        max_length=12,
        choices=DeliveryState.choices,
        default=DeliveryState.PENDING,
    )

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["recipient_parent", "is_read"]),
            models.Index(fields=["recipient_user", "is_read"]),
            models.Index(fields=["recipient_staff", "is_read"]),
            models.Index(fields=["category", "is_read"]),
            models.Index(fields=["delivery_state"]),
            models.Index(fields=["created_at"]),
            models.Index(fields=["event_key"]),
        ]
        constraints = [
            _non_blank_unique("event_key", "unique_non_blank_parent_notification_event_key"),
        ]

    def __str__(self):
        target = self.recipient_parent or self.recipient_staff or self.recipient_user
        return f"{target} • {self.title}"

    @property
    def ws_group_name(self) -> str:
        if self.recipient_user_id:
            return f"parent_user_{self.recipient_user_id}"
        if self.recipient_parent_id:
            return f"parent_profile_{self.recipient_parent_id}"
        if self.recipient_staff_id:
            return f"parent_staff_{self.recipient_staff_id}"
        return f"parent_notification_{self.pk}"

    def clean(self):
        has_user = bool(self.recipient_user_id)
        has_parent = bool(self.recipient_parent_id)
        has_staff = bool(self.recipient_staff_id)
        recipient_count = sum([has_user, has_parent, has_staff])

        if recipient_count == 0:
            raise ValidationError("Notification lazima iwe na recipient.")
        if has_parent and has_staff:
            raise ValidationError("Notification haiwezi kuwa ya parent na staff kwa wakati mmoja.")
        if recipient_count > 2:
            raise ValidationError("Recipient fields za notification zimewekwa vibaya.")

    def mark_as_read(self):
        if self.is_read:
            return
        now = timezone.now()
        self.is_read = True
        self.read_at = now
        self.cleared_from_counter_at = now
        self.delivery_state = self.DeliveryState.READ
        self.save(
            update_fields=[
                "is_read",
                "read_at",
                "cleared_from_counter_at",
                "delivery_state",
            ]
        )


class ParentNotificationDeliveryLog(TimeStampedModel):
    class Channel(models.TextChoices):
        WEBSOCKET = "websocket", "WebSocket"
        EMAIL = "email", "Email"
        SMS = "sms", "SMS"
        PUSH = "push", "Push"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        SENT = "sent", "Sent"
        FAILED = "failed", "Failed"

    notification = models.ForeignKey(
        ParentNotification,
        on_delete=models.CASCADE,
        related_name="delivery_logs",
    )
    channel = models.CharField(max_length=20, choices=Channel.choices)
    status = models.CharField(
        max_length=10,
        choices=Status.choices,
        default=Status.PENDING,
    )
    response_payload = models.JSONField(default=dict, blank=True)
    attempted_at = models.DateTimeField(default=timezone.now)
    delivered_at = models.DateTimeField(null=True, blank=True)
    error_message = models.TextField(blank=True)

    class Meta:
        ordering = ["-attempted_at", "-id"]
        indexes = [
            models.Index(fields=["notification", "channel"]),
            models.Index(fields=["status"]),
        ]


# ============================================================
# PRESENCE / WEBSOCKET TRACKING
# ============================================================


class ParentPresence(TimeStampedModel):
    class Status(models.TextChoices):
        ONLINE = "online", "Online"
        OFFLINE = "offline", "Offline"
        AWAY = "away", "Away"

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="parent_presence",
    )
    parent = models.ForeignKey(
        ParentUser,
        on_delete=models.CASCADE,
        related_name="presence_records",
        null=True,
        blank=True,
    )
    staff = models.ForeignKey(
        Staff,
        on_delete=models.CASCADE,
        related_name="parent_presence_records",
        null=True,
        blank=True,
    )
    status = models.CharField(
        max_length=10,
        choices=Status.choices,
        default=Status.OFFLINE,
    )
    last_seen_at = models.DateTimeField(default=timezone.now)
    active_room = models.ForeignKey(
        ParentChatRoom,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="active_presences",
    )
    active_connections = models.PositiveIntegerField(default=0)

    class Meta:
        indexes = [
            models.Index(fields=["status"]),
            models.Index(fields=["last_seen_at"]),
        ]

    def __str__(self):
        return f"{self.user} • {self.status}"

    def clean(self):
        if self.parent_id and self.staff_id:
            raise ValidationError("Presence record haiwezi kuwa ya parent na staff kwa wakati mmoja.")


class ParentWebSocketSession(TimeStampedModel):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="parent_websocket_sessions",
    )
    room = models.ForeignKey(
        ParentChatRoom,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="websocket_sessions",
    )
    session_key = models.CharField(max_length=120, db_index=True)
    channel_name = models.CharField(max_length=255, blank=True)
    path = models.CharField(max_length=255, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.TextField(blank=True)

    connected_at = models.DateTimeField(default=timezone.now)
    disconnected_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["-connected_at", "-id"]
        indexes = [
            models.Index(fields=["user", "is_active"]),
            models.Index(fields=["room", "is_active"]),
            models.Index(fields=["session_key"]),
            models.Index(fields=["connected_at"]),
        ]

    def __str__(self):
        return f"{self.user} • {self.session_key}"

    def disconnect(self):
        if not self.is_active:
            return
        self.is_active = False
        self.disconnected_at = timezone.now()
        self.save(update_fields=["is_active", "disconnected_at"])
