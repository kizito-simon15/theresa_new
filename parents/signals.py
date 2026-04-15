from __future__ import annotations

from typing import Iterable, Optional

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models.signals import post_delete, post_save, pre_save
from django.dispatch import receiver
from django.utils import timezone

from accounts.models import ParentUser

from .models import (
    ParentAnnouncementRecipient,
    ParentChallengeCase,
    ParentChallengeEvent,
    ParentChatMessage,
    ParentChatMessageRead,
    ParentChatMessageReceipt,
    ParentChatParticipant,
    ParentChatRoom,
    ParentForumReply,
    ParentNotification,
)

try:
    from accounts.utils import user_for_staff
except Exception:  # pragma: no cover
    user_for_staff = None  # type: ignore

from .utils import (
    announcement_unread_count_for_parent,
    challenge_unread_notification_count_for_parent,
    chat_unread_count_for_parent,
    forum_unread_count_for_parent,
    notification_unread_count_for_parent,
)

User = get_user_model()


# ============================================================
# GENERIC HELPERS
# ============================================================


def _safe_name(obj, default: str = "") -> str:
    if obj is None:
        return default

    for attr in ("username", "name", "title"):
        value = str(getattr(obj, attr, "") or "").strip()
        if value:
            return value

    parts = [
        str(getattr(obj, "firstname", "") or getattr(obj, "first_name", "")).strip(),
        str(getattr(obj, "middle_name", "") or "").strip(),
        str(getattr(obj, "surname", "") or getattr(obj, "last_name", "")).strip(),
    ]
    full_name = " ".join([p for p in parts if p]).strip()
    return full_name or default



def _distinct(items: Iterable[str]) -> list[str]:
    return sorted({item for item in items if item})



def _send_group_event(group_name: str, event_type: str, payload: dict):
    if not group_name:
        return

    channel_layer = get_channel_layer()
    if not channel_layer:
        return

    async_to_sync(channel_layer.group_send)(
        group_name,
        {
            "type": event_type,
            "payload": payload,
        },
    )



def _groups_for_identity(*, user_id=None, parent_id=None, staff_id=None) -> list[str]:
    groups = []
    if user_id:
        groups.append(f"parent_user_{user_id}")
    if parent_id:
        groups.append(f"parent_profile_{parent_id}")
    if staff_id:
        groups.append(f"parent_staff_{staff_id}")
    return _distinct(groups)



def _notification_group_names(notification: ParentNotification) -> list[str]:
    return _groups_for_identity(
        user_id=notification.recipient_user_id,
        parent_id=notification.recipient_parent_id,
        staff_id=notification.recipient_staff_id,
    )



def _count_unread_for_notification_target(notification: ParentNotification) -> int:
    qs = ParentNotification.objects.filter(is_read=False)

    if notification.recipient_participant_id:
        return qs.filter(recipient_participant_id=notification.recipient_participant_id).count()
    if notification.recipient_user_id:
        return qs.filter(recipient_user_id=notification.recipient_user_id).count()
    if notification.recipient_parent_id:
        return qs.filter(recipient_parent_id=notification.recipient_parent_id).count()
    if notification.recipient_staff_id:
        return qs.filter(recipient_staff_id=notification.recipient_staff_id).count()
    return 0



def _parent_for_user_id(user_id: Optional[int]) -> Optional[ParentUser]:
    if not user_id:
        return None
    try:
        return ParentUser.objects.filter(pk=user_id).first()
    except Exception:
        return None



def _notification_count_actor(notification: ParentNotification):
    if notification.recipient_parent_id:
        return notification.recipient_parent

    if notification.recipient_user_id:
        parent = _parent_for_user_id(notification.recipient_user_id)
        if parent is not None:
            return parent

    return None



def _notification_counts(notification: ParentNotification) -> dict:
    actor = _notification_count_actor(notification)
    if actor is not None:
        unread_total = notification_unread_count_for_parent(actor)
        return {
            "unread": unread_total,
            "unread_total": unread_total,
            "chat_unread": chat_unread_count_for_parent(actor),
            "challenge_unread": challenge_unread_notification_count_for_parent(actor),
            "announcement_unread": announcement_unread_count_for_parent(actor),
            "forum_unread": forum_unread_count_for_parent(actor),
        }

    fallback_unread = _count_unread_for_notification_target(notification)
    return {
        "unread": fallback_unread,
        "unread_total": fallback_unread,
        "chat_unread": 0,
        "challenge_unread": 0,
        "announcement_unread": 0,
        "forum_unread": 0,
    }



def _serialize_notification(notification: ParentNotification) -> dict:
    return {
        "type": "notification.push",
        "notification": {
            "id": notification.id,
            "event_key": getattr(notification, "event_key", ""),
            "category": notification.category,
            "title": notification.title,
            "body": notification.body,
            "action_url": notification.action_url,
            "room_id": notification.room_id,
            "message_id": notification.message_id,
            "challenge_case_id": notification.challenge_case_id,
            "announcement_id": notification.announcement_id,
            "forum_topic_id": notification.forum_topic_id,
            "is_read": notification.is_read,
            "created_at": notification.created_at.isoformat() if notification.created_at else None,
            "read_at": notification.read_at.isoformat() if notification.read_at else None,
            "payload": notification.payload or {},
        },
        "counts": _notification_counts(notification),
    }



def _serialize_notification_read(notification: ParentNotification) -> dict:
    return {
        "type": "notification.read",
        "notification_id": notification.id,
        "read_at": notification.read_at.isoformat() if notification.read_at else None,
        "counts": _notification_counts(notification),
    }



def _participant_is_sender(
    participant: ParentChatParticipant,
    message: ParentChatMessage,
) -> bool:
    return any(
        [
            bool(participant.user_id and participant.user_id == message.sender_user_id),
            bool(participant.parent_id and participant.parent_id == message.sender_parent_id),
            bool(participant.staff_id and participant.staff_id == message.sender_staff_id),
        ]
    )



def _message_sender_display_name(message: ParentChatMessage) -> str:
    return (
        _safe_name(message.sender_parent)
        or _safe_name(message.sender_staff)
        or _safe_name(message.sender_user)
        or message.sender_role
    )



def _message_preview(message: ParentChatMessage) -> str:
    text = (message.body or "").strip()
    if text:
        return text[:180]

    type_map = {
        ParentChatMessage.MessageType.VOICE_NOTE: "Ametuma voice note.",
        ParentChatMessage.MessageType.IMAGE: "Ametuma picha.",
        ParentChatMessage.MessageType.PDF: "Ametuma PDF.",
        ParentChatMessage.MessageType.AUDIO: "Ametuma audio.",
        ParentChatMessage.MessageType.FILE: "Ametuma file.",
        ParentChatMessage.MessageType.MIXED: "Ametuma ujumbe wenye attachments.",
        ParentChatMessage.MessageType.SYSTEM: "Ujumbe wa mfumo.",
    }
    preview = type_map.get(message.message_type)
    if preview:
        return preview

    first_attachment = message.attachments.order_by("created_at", "id").first()
    if first_attachment:
        return f"Ametuma {first_attachment.get_kind_display().lower()}."

    return "Ujumbe mpya."



def _sync_room_participant_count(room_id: int):
    if not room_id:
        return

    count = ParentChatParticipant.objects.filter(room_id=room_id, is_active=True).count()
    ParentChatRoom.objects.filter(pk=room_id).update(
        participant_count=count,
        updated_at=timezone.now(),
    )



def _ensure_room_message_cache(message: ParentChatMessage):
    room = message.room
    should_update = (
        room.last_message_id != message.id
        or room.last_message_at is None
        or (message.created_at and room.last_message_at and message.created_at >= room.last_message_at)
        or not room.last_message_text
    )
    if not should_update:
        return

    ParentChatRoom.objects.filter(pk=room.pk).update(
        last_message=message,
        last_message_text=_message_preview(message),
        last_message_sender_role=message.sender_role,
        last_message_at=message.created_at or timezone.now(),
        updated_at=timezone.now(),
    )



def _create_notification_once(*, event_key: str, **kwargs) -> ParentNotification:
    notification, _ = ParentNotification.objects.get_or_create(
        event_key=event_key,
        defaults=kwargs,
    )
    return notification



def _challenge_url(case_id: int) -> str:
    return f"/parents/challenges/{case_id}/"



def _chat_url(room_id: int) -> str:
    return f"/parents/chat/{room_id}/"



def _forum_url(topic_id: int) -> str:
    return f"/parents/forum/{topic_id}/"



def _announcement_url(recipient_id: int) -> str:
    return f"/parents/announcements/{recipient_id}/"



def _push_notification_groups(notification: ParentNotification, *, created: bool, old_is_read=None):
    groups = _notification_group_names(notification)
    if not groups:
        return

    if created:
        payload = _serialize_notification(notification)
        event_type = "notification.push"
    elif old_is_read is False and notification.is_read is True:
        payload = _serialize_notification_read(notification)
        event_type = "notification.push"
    else:
        return

    for group_name in groups:
        _send_group_event(group_name=group_name, event_type=event_type, payload=payload)



def _user_for_parent(parent):
    if not parent:
        return None

    linked = (
        getattr(parent, "user_ptr", None)
        or getattr(parent, "customuser_ptr", None)
        or getattr(parent, "customuser", None)
    )
    if linked is not None:
        return linked

    try:
        return User.objects.filter(pk=parent.pk).first()
    except Exception:
        return None



def _user_for_staff_safe(staff):
    if not staff:
        return None

    if callable(user_for_staff):
        try:
            return user_for_staff(staff)
        except Exception:
            pass

    direct_user = getattr(staff, "user", None)
    if direct_user is not None:
        return direct_user

    return None



def _create_message_seen_notification(receipt: ParentChatMessageReceipt, old_seen_at):
    if receipt.is_sender:
        return
    if not receipt.seen_at or old_seen_at == receipt.seen_at:
        return

    message = receipt.message
    seen_by = receipt.participant

    _create_notification_once(
        event_key=f"msg-read-{message.id}-by-{seen_by.id}",
        recipient_user=message.sender_user,
        recipient_parent=message.sender_parent,
        recipient_staff=message.sender_staff,
        category=ParentNotification.Category.MESSAGE_READ,
        title=(
            f"Ujumbe wako umesomwa na "
            f"{_safe_name(seen_by.parent) or _safe_name(seen_by.staff) or _safe_name(seen_by.user) or seen_by.role}"
        ),
        body=_message_preview(message),
        action_url=_chat_url(message.room_id),
        room=message.room,
        message=message,
        payload={
            "room_id": message.room_id,
            "message_id": message.id,
            "seen_by_participant_id": seen_by.id,
            "seen_at": receipt.seen_at.isoformat(),
        },
        pushed_at=timezone.now(),
        delivery_state=ParentNotification.DeliveryState.SENT,
    )



def _create_challenge_event(
    *,
    case: ParentChallengeCase,
    action: str,
    actor=None,
    note: str = "",
    visible_to_parent: bool = True,
    metadata: Optional[dict] = None,
):
    ParentChallengeEvent.objects.create(
        challenge_case=case,
        action=action,
        actor=actor,
        note=note,
        visible_to_parent=visible_to_parent,
        metadata=metadata or {},
    )



def _announcement_notification_event_key(instance: ParentAnnouncementRecipient) -> str:
    academic_id = getattr(instance.announcement, "academic_announcement_id", None)
    if academic_id:
        return f"academic-announcement-{academic_id}-to-{instance.parent_id}"
    return f"announcement-recipient-{instance.announcement_id}-{instance.parent_id}"


# ============================================================
# PARTICIPANT COUNT SYNC
# ============================================================


@receiver(post_save, sender=ParentChatParticipant)
def parent_chat_participant_saved(sender, instance: ParentChatParticipant, **kwargs):
    transaction.on_commit(lambda: _sync_room_participant_count(instance.room_id))


@receiver(post_delete, sender=ParentChatParticipant)
def parent_chat_participant_deleted(sender, instance: ParentChatParticipant, **kwargs):
    transaction.on_commit(lambda: _sync_room_participant_count(instance.room_id))


# ============================================================
# CHAT MESSAGE SAFETY NET
# ============================================================


@receiver(post_save, sender=ParentChatMessage)
def parent_chat_message_created(sender, instance: ParentChatMessage, created: bool, **kwargs):
    if not created:
        return

    def _after_commit():
        message = (
            ParentChatMessage.objects.select_related(
                "room",
                "sender_user",
                "sender_parent",
                "sender_staff",
            )
            .prefetch_related("attachments")
            .get(pk=instance.pk)
        )

        _ensure_room_message_cache(message)

        participants = list(
            ParentChatParticipant.objects.select_related("user", "parent", "staff")
            .filter(room_id=message.room_id, is_active=True)
            .order_by("id")
        )
        now = timezone.now()

        has_receipts = ParentChatMessageReceipt.objects.filter(message=message).exists()
        has_notifications = ParentNotification.objects.filter(
            message=message,
            category=ParentNotification.Category.NEW_MESSAGE,
        ).exists()

        if not has_receipts:
            for participant in participants:
                is_sender = _participant_is_sender(participant, message)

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
                    ParentChatMessageRead.objects.update_or_create(
                        message=message,
                        participant=participant,
                        defaults={"read_at": now},
                    )
                    ParentChatParticipant.objects.filter(pk=participant.pk).update(
                        last_seen_at=now,
                        last_delivered_at=now,
                        last_read_at=now,
                        last_delivered_message=message,
                        last_read_message=message,
                        updated_at=now,
                    )
                else:
                    ParentChatParticipant.objects.filter(pk=participant.pk).update(
                        unread_count=(participant.unread_count or 0) + 1,
                        last_notified_at=now,
                        last_notified_message=message,
                        updated_at=now,
                    )

        message.refresh_receipt_counters()

        if has_notifications:
            return

        sender_name = _message_sender_display_name(message)
        preview = _message_preview(message)

        for participant in participants:
            if _participant_is_sender(participant, message):
                continue

            unread_count = (
                ParentChatParticipant.objects.filter(pk=participant.pk)
                .values_list("unread_count", flat=True)
                .first()
                or 0
            )

            _create_notification_once(
                event_key=f"msg-{message.id}-to-{participant.id}",
                recipient_user=participant.user,
                recipient_parent=participant.parent,
                recipient_staff=participant.staff,
                recipient_participant=participant,
                category=ParentNotification.Category.NEW_MESSAGE,
                title=f"Ujumbe mpya kutoka {sender_name}",
                body=preview,
                action_url=_chat_url(message.room_id),
                room=message.room,
                message=message,
                payload={
                    "room_id": message.room_id,
                    "message_id": message.id,
                    "sender_name": sender_name,
                    "sender_role": message.sender_role,
                    "thread_unread": unread_count,
                },
                pushed_at=now,
                delivery_state=ParentNotification.DeliveryState.SENT,
            )

    transaction.on_commit(_after_commit)


# ============================================================
# CHAT RECEIPT TRACKING
# ============================================================


@receiver(pre_save, sender=ParentChatMessageReceipt)
def parent_chat_receipt_capture_old_values(sender, instance: ParentChatMessageReceipt, **kwargs):
    if not instance.pk:
        instance._old_delivered_at = None
        instance._old_seen_at = None
        return

    old = (
        ParentChatMessageReceipt.objects.filter(pk=instance.pk)
        .values("delivered_at", "seen_at")
        .first()
    ) or {}
    instance._old_delivered_at = old.get("delivered_at")
    instance._old_seen_at = old.get("seen_at")


@receiver(post_save, sender=ParentChatMessageReceipt)
def parent_chat_receipt_saved(sender, instance: ParentChatMessageReceipt, created: bool, **kwargs):
    old_seen_at = getattr(instance, "_old_seen_at", None)

    def _after_commit():
        try:
            message = ParentChatMessage.objects.get(pk=instance.message_id)
            message.refresh_receipt_counters()
        except ParentChatMessage.DoesNotExist:
            return

        _create_message_seen_notification(instance, old_seen_at)

    transaction.on_commit(_after_commit)


# ============================================================
# MESSAGE READ SAFETY NET
# ============================================================


@receiver(post_save, sender=ParentChatMessageRead)
def parent_chat_message_read_saved(sender, instance: ParentChatMessageRead, created: bool, **kwargs):
    def _after_commit():
        receipt, _ = ParentChatMessageReceipt.objects.get_or_create(
            message=instance.message,
            participant=instance.participant,
            defaults={
                "is_sender": False,
                "delivered_at": instance.read_at,
                "seen_at": instance.read_at,
            },
        )

        changed = False
        if receipt.delivered_at is None:
            receipt.delivered_at = instance.read_at
            changed = True
        if receipt.seen_at is None:
            receipt.seen_at = instance.read_at
            changed = True
        if changed:
            receipt.save(update_fields=["delivered_at", "seen_at", "updated_at"])

    transaction.on_commit(_after_commit)


# ============================================================
# NOTIFICATION PUSHES
# ============================================================


@receiver(pre_save, sender=ParentNotification)
def parent_notification_capture_old_state(sender, instance: ParentNotification, **kwargs):
    if not instance.pk:
        instance._old_is_read = None
        return

    old = ParentNotification.objects.filter(pk=instance.pk).values("is_read").first() or {}
    instance._old_is_read = old.get("is_read")


@receiver(post_save, sender=ParentNotification)
def parent_notification_saved(sender, instance: ParentNotification, created: bool, **kwargs):
    old_is_read = getattr(instance, "_old_is_read", None)
    transaction.on_commit(lambda: _push_notification_groups(instance, created=created, old_is_read=old_is_read))


# ============================================================
# FORUM REPLY NOTIFICATIONS
# ============================================================


@receiver(post_save, sender=ParentForumReply)
def parent_forum_reply_created(sender, instance: ParentForumReply, created: bool, **kwargs):
    if not created:
        return

    def _after_commit():
        topic = instance.topic
        topic_owner = getattr(topic, "created_by_parent", None)
        if not topic_owner:
            return

        if instance.sender_parent_id and instance.sender_parent_id == topic_owner.id:
            return

        _create_notification_once(
            event_key=f"forum-reply-{instance.id}-to-topic-owner-{topic_owner.id}",
            recipient_parent=topic_owner,
            recipient_user=_user_for_parent(topic_owner),
            category=ParentNotification.Category.FORUM_REPLY,
            title=f"Comment mpya kwenye post yako: {_safe_name(topic, 'Forum Topic')}",
            body=(instance.body or "").strip()[:255] or "Kuna comment mpya kwenye post yako.",
            action_url=_forum_url(topic.id),
            forum_topic=topic,
            payload={
                "topic_id": topic.id,
                "reply_id": instance.id,
            },
            pushed_at=timezone.now(),
            delivery_state=ParentNotification.DeliveryState.SENT,
        )

    transaction.on_commit(_after_commit)


# ============================================================
# CHALLENGE EVENTS / NOTIFICATIONS
# ============================================================


@receiver(pre_save, sender=ParentChallengeCase)
def parent_challenge_capture_old_values(sender, instance: ParentChallengeCase, **kwargs):
    if not instance.pk:
        instance._old_status = None
        instance._old_assigned_staff_id = None
        instance._old_escalated_to_id = None
        return

    old = (
        ParentChallengeCase.objects.filter(pk=instance.pk)
        .values("status", "assigned_staff_id", "escalated_to_id")
        .first()
    ) or {}
    instance._old_status = old.get("status")
    instance._old_assigned_staff_id = old.get("assigned_staff_id")
    instance._old_escalated_to_id = old.get("escalated_to_id")


@receiver(post_save, sender=ParentChallengeCase)
def parent_challenge_saved(sender, instance: ParentChallengeCase, created: bool, **kwargs):
    old_status = getattr(instance, "_old_status", None)
    old_assigned_staff_id = getattr(instance, "_old_assigned_staff_id", None)
    old_escalated_to_id = getattr(instance, "_old_escalated_to_id", None)

    def _after_commit():
        if created:
            _create_challenge_event(
                case=instance,
                action=ParentChallengeEvent.Action.CREATED,
                actor=instance.opened_by,
                note=instance.title,
                metadata={"challenge_type": instance.challenge_type},
            )

            if instance.assigned_staff_id:
                _create_notification_once(
                    event_key=f"challenge-created-{instance.id}-to-staff-{instance.assigned_staff_id}",
                    recipient_staff=instance.assigned_staff,
                    recipient_user=_user_for_staff_safe(instance.assigned_staff),
                    category=ParentNotification.Category.CHALLENGE_UPDATE,
                    title=f"Challenge mpya: {instance.title}",
                    body=(instance.description or "")[:255],
                    action_url=_challenge_url(instance.id),
                    challenge_case=instance,
                    payload={
                        "challenge_case_id": instance.id,
                        "status": instance.status,
                    },
                    pushed_at=timezone.now(),
                    delivery_state=ParentNotification.DeliveryState.SENT,
                )
            return

        if old_status and old_status != instance.status:
            action_map = {
                ParentChallengeCase.Status.RESOLVED: ParentChallengeEvent.Action.RESOLVED,
                ParentChallengeCase.Status.CLOSED: ParentChallengeEvent.Action.CLOSED,
                ParentChallengeCase.Status.ESCALATED: ParentChallengeEvent.Action.ESCALATED,
            }
            _create_challenge_event(
                case=instance,
                action=action_map.get(instance.status, ParentChallengeEvent.Action.STATUS_CHANGED),
                actor=instance.resolved_by or instance.opened_by,
                note=f"Status imebadilika kutoka {old_status} kwenda {instance.status}",
                metadata={"from": old_status, "to": instance.status},
            )

            _create_notification_once(
                event_key=f"challenge-status-{instance.id}-{old_status}-to-{instance.status}",
                recipient_parent=instance.parent,
                recipient_user=_user_for_parent(instance.parent),
                category=ParentNotification.Category.CHALLENGE_UPDATE,
                title=f"Challenge update: {instance.title}",
                body=f"Status imebadilika kuwa {instance.get_status_display()}.",
                action_url=_challenge_url(instance.id),
                challenge_case=instance,
                payload={
                    "challenge_case_id": instance.id,
                    "from": old_status,
                    "to": instance.status,
                },
                pushed_at=timezone.now(),
                delivery_state=ParentNotification.DeliveryState.SENT,
            )

        if old_assigned_staff_id != instance.assigned_staff_id and instance.assigned_staff_id:
            _create_challenge_event(
                case=instance,
                action=(
                    ParentChallengeEvent.Action.REASSIGNED
                    if old_assigned_staff_id else ParentChallengeEvent.Action.ASSIGNED
                ),
                actor=instance.opened_by,
                note=f"Challenge imepelekwa kwa {_safe_name(instance.assigned_staff, 'staff')}",
                metadata={
                    "old_assigned_staff_id": old_assigned_staff_id,
                    "assigned_staff_id": instance.assigned_staff_id,
                },
            )

            _create_notification_once(
                event_key=f"challenge-assigned-{instance.id}-staff-{instance.assigned_staff_id}",
                recipient_staff=instance.assigned_staff,
                recipient_user=_user_for_staff_safe(instance.assigned_staff),
                category=ParentNotification.Category.CHALLENGE_UPDATE,
                title=f"Challenge umepewa: {instance.title}",
                body=(instance.description or "")[:255],
                action_url=_challenge_url(instance.id),
                challenge_case=instance,
                payload={
                    "challenge_case_id": instance.id,
                    "assigned_staff_id": instance.assigned_staff_id,
                },
                pushed_at=timezone.now(),
                delivery_state=ParentNotification.DeliveryState.SENT,
            )

        if old_escalated_to_id != instance.escalated_to_id and instance.escalated_to_id:
            _create_challenge_event(
                case=instance,
                action=ParentChallengeEvent.Action.ESCALATED,
                actor=instance.opened_by,
                note=f"Challenge imeescalate kwa {_safe_name(instance.escalated_to, 'staff')}",
                metadata={
                    "old_escalated_to_id": old_escalated_to_id,
                    "escalated_to_id": instance.escalated_to_id,
                },
            )

            _create_notification_once(
                event_key=f"challenge-escalated-{instance.id}-staff-{instance.escalated_to_id}",
                recipient_staff=instance.escalated_to,
                recipient_user=_user_for_staff_safe(instance.escalated_to),
                category=ParentNotification.Category.CHALLENGE_UPDATE,
                title=f"Challenge imeescalate kwako: {instance.title}",
                body=(instance.description or "")[:255],
                action_url=_challenge_url(instance.id),
                challenge_case=instance,
                payload={
                    "challenge_case_id": instance.id,
                    "escalated_to_id": instance.escalated_to_id,
                },
                pushed_at=timezone.now(),
                delivery_state=ParentNotification.DeliveryState.SENT,
            )

    transaction.on_commit(_after_commit)


# ============================================================
# ANNOUNCEMENT RECIPIENT NOTIFICATIONS
# ============================================================


@receiver(post_save, sender=ParentAnnouncementRecipient)
def parent_announcement_recipient_created(sender, instance: ParentAnnouncementRecipient, created: bool, **kwargs):
    if not created:
        return

    def _after_commit():
        _create_notification_once(
            event_key=_announcement_notification_event_key(instance),
            recipient_parent=instance.parent,
            recipient_user=_user_for_parent(instance.parent),
            category=ParentNotification.Category.ANNOUNCEMENT,
            title=instance.announcement.title,
            body=(instance.announcement.body or "")[:255],
            action_url=_announcement_url(instance.id),
            announcement=instance.announcement,
            payload={
                "announcement_id": instance.announcement_id,
                "recipient_id": instance.id,
            },
            pushed_at=timezone.now(),
            delivery_state=ParentNotification.DeliveryState.SENT,
        )

    transaction.on_commit(_after_commit)
