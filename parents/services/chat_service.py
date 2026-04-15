from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from django.db import transaction
from django.utils import timezone

from ..models import (
    ParentChatMessage,
    ParentChatMessageAttachment,
    ParentChatMessageRead,
    ParentChatMessageReceipt,
    ParentChatParticipant,
    ParentChatRoom,
    ParentNotification,
)


# ============================================================
# CONSTANT MAPS
# ============================================================

ATTACHMENT_MESSAGE_TYPE_MAP = {
    ParentChatMessageAttachment.Kind.VOICE_NOTE: ParentChatMessage.MessageType.VOICE_NOTE,
    ParentChatMessageAttachment.Kind.IMAGE: ParentChatMessage.MessageType.IMAGE,
    ParentChatMessageAttachment.Kind.PDF: ParentChatMessage.MessageType.PDF,
    ParentChatMessageAttachment.Kind.AUDIO: ParentChatMessage.MessageType.AUDIO,
    ParentChatMessageAttachment.Kind.FILE: ParentChatMessage.MessageType.FILE,
}

ROOM_TARGET_TO_PARTICIPANT_ROLE = {
    ParentChatRoom.RouteTarget.ACADEMIC: ParentChatParticipant.Role.ACADEMIC,
    ParentChatRoom.RouteTarget.CLASS_TEACHER: ParentChatParticipant.Role.CLASS_TEACHER,
    ParentChatRoom.RouteTarget.SUBJECT_TEACHER: ParentChatParticipant.Role.SUBJECT_TEACHER,
    ParentChatRoom.RouteTarget.SUPPORT: ParentChatParticipant.Role.STAFF,
    ParentChatRoom.RouteTarget.ADMIN: ParentChatParticipant.Role.ADMIN,
    ParentChatRoom.RouteTarget.PARENT: ParentChatParticipant.Role.PARENT,
    ParentChatRoom.RouteTarget.SYSTEM: ParentChatParticipant.Role.SYSTEM,
}


# ============================================================
# RESULT TYPES
# ============================================================

@dataclass
class ChatSendResult:
    message: ParentChatMessage
    room: ParentChatRoom
    notifications: list[ParentNotification]


@dataclass
class ChatReadResult:
    participant: ParentChatParticipant
    room: ParentChatRoom
    upto_message: ParentChatMessage
    changed_message_ids: list[int]
    cleared_notifications: int


# ============================================================
# LOW LEVEL HELPERS
# ============================================================


def trim_text(value) -> str:
    return (value or "").strip()



def normalize_participant_role(role: str) -> str:
    role = trim_text(role)

    if role in ROOM_TARGET_TO_PARTICIPANT_ROLE:
        return ROOM_TARGET_TO_PARTICIPANT_ROLE[role]

    allowed_roles = {
        ParentChatParticipant.Role.PARENT,
        ParentChatParticipant.Role.ACADEMIC,
        ParentChatParticipant.Role.CLASS_TEACHER,
        ParentChatParticipant.Role.SUBJECT_TEACHER,
        ParentChatParticipant.Role.STAFF,
        ParentChatParticipant.Role.ADMIN,
        ParentChatParticipant.Role.MODERATOR,
        ParentChatParticipant.Role.SYSTEM,
    }
    if role in allowed_roles:
        return role

    return ParentChatParticipant.Role.STAFF



def participant_display_name(participant: ParentChatParticipant) -> str:
    obj = participant.parent or participant.staff or participant.user
    if obj is None:
        return "Participant"

    for attr in ("username", "name"):
        value = str(getattr(obj, attr, "") or "").strip()
        if value:
            return value

    parts = [
        str(getattr(obj, "firstname", "") or getattr(obj, "first_name", "")).strip(),
        str(getattr(obj, "middle_name", "") or "").strip(),
        str(getattr(obj, "surname", "") or getattr(obj, "last_name", "")).strip(),
    ]
    full_name = " ".join([p for p in parts if p]).strip()
    return full_name or str(obj)



def attachment_kind_for_file_name(filename: str) -> str:
    filename = trim_text(filename).lower()
    ext = filename.rsplit(".", 1)[-1] if "." in filename else ""

    if ext in {"jpg", "jpeg", "png", "webp", "gif"}:
        return ParentChatMessageAttachment.Kind.IMAGE
    if ext == "pdf":
        return ParentChatMessageAttachment.Kind.PDF
    if ext in {"mp3", "wav", "m4a", "ogg", "aac"}:
        return ParentChatMessageAttachment.Kind.AUDIO
    return ParentChatMessageAttachment.Kind.FILE



def message_preview(message: ParentChatMessage) -> str:
    body = trim_text(message.body)
    if body:
        return body[:180]

    first_attachment = message.attachments.order_by("created_at", "id").first()
    if not first_attachment:
        return "Ujumbe mpya."

    try:
        label = first_attachment.get_kind_display()
    except Exception:
        label = first_attachment.kind

    return f"[{label}]"



def message_type_for_payload(body: str, kinds: list[str]) -> str:
    body = trim_text(body)
    kinds = [kind for kind in kinds if kind]

    if body and kinds:
        return ParentChatMessage.MessageType.MIXED
    if body and not kinds:
        return ParentChatMessage.MessageType.TEXT
    if len(kinds) == 1:
        return ATTACHMENT_MESSAGE_TYPE_MAP.get(kinds[0], ParentChatMessage.MessageType.FILE)
    if len(kinds) > 1:
        return ParentChatMessage.MessageType.MIXED
    return ParentChatMessage.MessageType.TEXT



def _participant_matches_sender(
    participant: ParentChatParticipant,
    sender_participant: ParentChatParticipant,
) -> bool:
    return any(
        [
            bool(participant.user_id and participant.user_id == sender_participant.user_id),
            bool(participant.parent_id and participant.parent_id == sender_participant.parent_id),
            bool(participant.staff_id and participant.staff_id == sender_participant.staff_id),
        ]
    )



def _has_any_upload_in_cleaned_data(cleaned_data: dict) -> bool:
    return any(
        [
            cleaned_data.get("voice_note"),
            cleaned_data.get("image"),
            cleaned_data.get("pdf_file"),
            cleaned_data.get("audio_file"),
            cleaned_data.get("attachment"),
            bool(cleaned_data.get("extra_attachments")),
        ]
    )



def _assert_room_allows_payload(*, room: ParentChatRoom, body: str, cleaned_data: dict) -> None:
    if trim_text(body) and not room.allow_text:
        raise ValueError("Room hairuhusu text messages.")

    if cleaned_data.get("voice_note") and not room.allow_voice_notes:
        raise ValueError("Room hairuhusu voice notes.")

    if cleaned_data.get("image") and not room.allow_images:
        raise ValueError("Room hairuhusu picha.")

    if cleaned_data.get("pdf_file") and not room.allow_pdf:
        raise ValueError("Room hairuhusu PDF.")

    if cleaned_data.get("audio_file") and not room.allow_audio:
        raise ValueError("Room hairuhusu audio.")

    if cleaned_data.get("attachment") and not room.allow_other_files:
        raise ValueError("Room hairuhusu attachment.")

    if cleaned_data.get("extra_attachments") and not room.allow_other_files:
        raise ValueError("Room hairuhusu attachments.")



def ensure_participant(
    *,
    room: ParentChatRoom,
    role: str,
    user=None,
    parent=None,
    staff=None,
    can_send: bool = True,
    can_upload: bool = True,
    can_moderate: bool = False,
) -> ParentChatParticipant:
    normalized_role = normalize_participant_role(role)

    defaults = {
        "role": normalized_role,
        "can_send": can_send,
        "can_upload": can_upload,
        "can_moderate": can_moderate,
        "is_active": True,
    }

    if user is not None:
        participant, _ = ParentChatParticipant.objects.get_or_create(
            room=room,
            user=user,
            defaults={**defaults, "parent": parent, "staff": staff},
        )
    elif parent is not None:
        participant, _ = ParentChatParticipant.objects.get_or_create(
            room=room,
            parent=parent,
            defaults={**defaults, "user": user, "staff": staff},
        )
    elif staff is not None:
        participant, _ = ParentChatParticipant.objects.get_or_create(
            room=room,
            staff=staff,
            defaults={**defaults, "user": user, "parent": parent},
        )
    else:
        raise ValueError("Participant identity inahitajika.")

    changed = False

    update_map = {
        "role": normalized_role,
        "can_send": can_send,
        "can_upload": can_upload,
        "can_moderate": can_moderate,
    }

    for field, value in update_map.items():
        if getattr(participant, field) != value:
            setattr(participant, field, value)
            changed = True

    if not participant.is_active:
        participant.is_active = True
        participant.left_at = None
        changed = True

    if user is not None and participant.user_id is None:
        participant.user = user
        changed = True
    if parent is not None and participant.parent_id is None:
        participant.parent = parent
        changed = True
    if staff is not None and participant.staff_id is None:
        participant.staff = staff
        changed = True

    if changed:
        participant.save()

    return participant


# ============================================================
# ATTACHMENTS
# ============================================================


def save_message_attachments(
    *,
    message: ParentChatMessage,
    cleaned_data: dict,
    uploaded_by=None,
) -> list[str]:
    created_kinds: list[str] = []

    upload_map = [
        ("voice_note", ParentChatMessageAttachment.Kind.VOICE_NOTE),
        ("image", ParentChatMessageAttachment.Kind.IMAGE),
        ("pdf_file", ParentChatMessageAttachment.Kind.PDF),
        ("audio_file", ParentChatMessageAttachment.Kind.AUDIO),
        ("attachment", ParentChatMessageAttachment.Kind.FILE),
    ]

    for field_name, kind in upload_map:
        uploaded = cleaned_data.get(field_name)
        if not uploaded:
            continue

        ParentChatMessageAttachment.objects.create(
            message=message,
            kind=kind,
            file=uploaded,
            original_name=getattr(uploaded, "name", ""),
            uploaded_by=uploaded_by,
        )
        created_kinds.append(kind)

    for uploaded in cleaned_data.get("extra_attachments") or []:
        if not uploaded:
            continue

        kind = attachment_kind_for_file_name(getattr(uploaded, "name", ""))
        ParentChatMessageAttachment.objects.create(
            message=message,
            kind=kind,
            file=uploaded,
            original_name=getattr(uploaded, "name", ""),
            uploaded_by=uploaded_by,
        )
        created_kinds.append(kind)

    return created_kinds


# ============================================================
# ROOM CACHE / COUNTERS
# ============================================================


def refresh_room_last_message(room: ParentChatRoom, message: ParentChatMessage) -> None:
    room.last_message = message
    room.last_message_text = message_preview(message)
    room.last_message_sender_role = message.sender_role
    room.last_message_at = message.created_at or timezone.now()
    room.participant_count = room.participants.filter(is_active=True).count()
    room.save(
        update_fields=[
            "last_message",
            "last_message_text",
            "last_message_sender_role",
            "last_message_at",
            "participant_count",
            "updated_at",
        ]
    )



def refresh_message_counters(message: ParentChatMessage) -> None:
    message.refresh_receipt_counters()


# ============================================================
# NOTIFICATIONS
# ============================================================


def create_new_message_notification(
    *,
    participant: ParentChatParticipant,
    sender_participant: ParentChatParticipant,
    message: ParentChatMessage,
    room: ParentChatRoom,
    now=None,
) -> ParentNotification:
    now = now or timezone.now()
    event_key = f"msg-{message.id}-to-{participant.id}"

    notification, _ = ParentNotification.objects.get_or_create(
        event_key=event_key,
        defaults={
            "recipient_user": participant.user,
            "recipient_parent": participant.parent,
            "recipient_staff": participant.staff,
            "recipient_participant": participant,
            "category": ParentNotification.Category.NEW_MESSAGE,
            "title": f"Ujumbe mpya kutoka {participant_display_name(sender_participant)}",
            "body": message_preview(message),
            "action_url": f"/parents/chat/{room.id}/",
            "room": room,
            "message": message,
            "payload": {
                "room_id": room.id,
                "message_id": message.id,
                "participant_id": participant.id,
                "thread_unread": participant.unread_count,
                "sender_role": message.sender_role,
            },
            "pushed_at": now,
            "delivery_state": ParentNotification.DeliveryState.SENT,
        },
    )
    return notification


# ============================================================
# SEND MESSAGE
# ============================================================


def send_chat_message(
    *,
    room: ParentChatRoom,
    sender_participant: ParentChatParticipant,
    body: str,
    cleaned_data: Optional[dict] = None,
    uploaded_by=None,
    reply_to: Optional[ParentChatMessage] = None,
    client_uid: str = "",
) -> ChatSendResult:
    cleaned_data = cleaned_data or {}
    body = trim_text(body)
    client_uid = trim_text(client_uid)
    now = timezone.now()

    if sender_participant.room_id != room.id:
        raise ValueError("Sender participant si wa room hii.")

    if not sender_participant.is_active:
        raise ValueError("Participant si active.")

    if sender_participant.is_muted or not sender_participant.can_send:
        raise ValueError("Participant haruhusiwi kutuma ujumbe.")

    if _has_any_upload_in_cleaned_data(cleaned_data) and not sender_participant.can_upload:
        raise ValueError("Participant haruhusiwi kutuma attachments.")

    if room.status in {ParentChatRoom.Status.CLOSED, ParentChatRoom.Status.ARCHIVED}:
        raise ValueError("Room imefungwa au imewekwa archive.")

    if reply_to and reply_to.room_id != room.id:
        raise ValueError("Reply target si ya room hii.")

    if not body and not _has_any_upload_in_cleaned_data(cleaned_data):
        raise ValueError("Message haina text wala attachment.")

    _assert_room_allows_payload(room=room, body=body, cleaned_data=cleaned_data)

    if client_uid:
        existing = ParentChatMessage.objects.filter(room=room, client_uid=client_uid).first()
        if existing:
            return ChatSendResult(message=existing, room=room, notifications=[])

    with transaction.atomic():
        provisional_body = body or "[Attachment]"

        message = ParentChatMessage.objects.create(
            room=room,
            sender_user=sender_participant.user,
            sender_parent=sender_participant.parent,
            sender_staff=sender_participant.staff,
            sender_role=sender_participant.role,
            message_type=ParentChatMessage.MessageType.TEXT,
            body=provisional_body,
            reply_to=reply_to,
            client_uid=client_uid,
            delivered_to_room_at=now,
            is_internal_note=bool(cleaned_data.get("is_internal_note")),
        )

        created_kinds = save_message_attachments(
            message=message,
            cleaned_data=cleaned_data,
            uploaded_by=uploaded_by,
        )

        message.body = body or ""
        message.message_type = message_type_for_payload(body, created_kinds)
        message.save(update_fields=["body", "message_type", "updated_at", "is_internal_note"])

        participants = list(
            ParentChatParticipant.objects.select_related("user", "parent", "staff")
            .filter(room=room, is_active=True)
            .order_by("id")
        )

        notifications: list[ParentNotification] = []

        for participant in participants:
            is_sender = _participant_matches_sender(participant, sender_participant)

            ParentChatMessageReceipt.objects.get_or_create(
                message=message,
                participant=participant,
                defaults={
                    "is_sender": is_sender,
                    "delivered_at": now if is_sender else None,
                    "seen_at": now if is_sender else None,
                },
            )

            if is_sender:
                participant.last_seen_at = now
                participant.last_delivered_at = now
                participant.last_read_at = now
                participant.last_delivered_message = message
                participant.last_read_message = message
                participant.save(
                    update_fields=[
                        "last_seen_at",
                        "last_delivered_at",
                        "last_read_at",
                        "last_delivered_message",
                        "last_read_message",
                        "updated_at",
                    ]
                )
                ParentChatMessageRead.objects.update_or_create(
                    message=message,
                    participant=participant,
                    defaults={"read_at": now},
                )
                continue

            participant.unread_count = (participant.unread_count or 0) + 1
            participant.last_notified_at = now
            participant.last_notified_message = message
            participant.save(
                update_fields=[
                    "unread_count",
                    "last_notified_at",
                    "last_notified_message",
                    "updated_at",
                ]
            )

            notifications.append(
                create_new_message_notification(
                    participant=participant,
                    sender_participant=sender_participant,
                    message=message,
                    room=room,
                    now=now,
                )
            )

        refresh_room_last_message(room, message)
        refresh_message_counters(message)

        return ChatSendResult(message=message, room=room, notifications=notifications)


# ============================================================
# MARK ROOM READ
# ============================================================


def mark_room_read_upto(
    *,
    participant: ParentChatParticipant,
    room: ParentChatRoom,
    message: ParentChatMessage,
) -> ChatReadResult:
    now = timezone.now()

    if participant.room_id != room.id:
        raise ValueError("Participant si wa room hii.")

    if message.room_id != room.id:
        raise ValueError("Message si ya room hii.")

    changed_message_ids: list[int] = []

    with transaction.atomic():
        receipts = list(
            ParentChatMessageReceipt.objects.select_related("message")
            .filter(
                participant=participant,
                is_sender=False,
                message__room=room,
                message__is_deleted=False,
                message_id__lte=message.id,
            )
            .order_by("message_id")
        )

        for receipt in receipts:
            changed = False

            if receipt.delivered_at is None:
                receipt.delivered_at = now
                changed = True

            if receipt.seen_at is None:
                receipt.seen_at = now
                changed = True

            if changed:
                receipt.save(update_fields=["delivered_at", "seen_at", "updated_at"])
                changed_message_ids.append(receipt.message_id)
                ParentChatMessageRead.objects.update_or_create(
                    message=receipt.message,
                    participant=participant,
                    defaults={"read_at": now},
                )

        participant.last_seen_at = now
        participant.last_delivered_at = now
        participant.last_read_at = now
        participant.last_delivered_message = message
        participant.last_read_message = message
        participant.unread_count = 0
        participant.unread_mentions_count = 0
        participant.save(
            update_fields=[
                "last_seen_at",
                "last_delivered_at",
                "last_read_at",
                "last_delivered_message",
                "last_read_message",
                "unread_count",
                "unread_mentions_count",
                "updated_at",
            ]
        )

        cleared_notifications = ParentNotification.objects.filter(
            room=room,
            recipient_participant=participant,
            is_read=False,
            category=ParentNotification.Category.NEW_MESSAGE,
        ).update(
            is_read=True,
            read_at=now,
            cleared_from_counter_at=now,
            delivery_state=ParentNotification.DeliveryState.READ,
        )

        for changed_message_id in sorted(set(changed_message_ids)):
            msg = ParentChatMessage.objects.filter(pk=changed_message_id).first()
            if msg:
                refresh_message_counters(msg)

    return ChatReadResult(
        participant=participant,
        room=room,
        upto_message=message,
        changed_message_ids=sorted(set(changed_message_ids)),
        cleared_notifications=cleared_notifications,
    )
