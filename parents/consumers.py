from __future__ import annotations

from typing import Any, Optional

from channels.db import aclose_old_connections, database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django.contrib.auth import get_user_model
from django.db import models
from django.utils import timezone

from accounts.models import ParentUser
from apps.staffs.models import Staff

try:
    from accounts.utils import user_for_staff
except Exception:  # pragma: no cover
    user_for_staff = None  # type: ignore

from .models import (
    ParentChatMessage,
    ParentChatMessageRead,
    ParentChatMessageReceipt,
    ParentChatParticipant,
    ParentChatRoom,
    ParentNotification,
    ParentPresence,
    ParentWebSocketSession,
)
from .services.chat_service import mark_room_read_upto, send_chat_message
from .utils import (
    actionable_notifications_qs,
    announcement_unread_count_for_parent,
    challenge_unread_notification_count_for_parent,
    chat_unread_count_for_parent,
    forum_unread_count_for_parent,
    notification_unread_count_for_parent,
    room_unread_count_for_participant,
)


# ============================================================
# SHARED CONSTANTS
# ============================================================

STAFF_ROLE_ATTRS = [
    "teacheruser",
    "academicuser",
    "headteacheruser",
    "bursoruser",
    "secretaryuser",
]

User = get_user_model()


# ============================================================
# SHARED HELPERS
# ============================================================


def _safe_full_name(obj, default: str = "") -> str:
    if obj is None:
        return default

    parts = [
        str(getattr(obj, "firstname", "") or getattr(obj, "first_name", "")).strip(),
        str(getattr(obj, "middle_name", "") or "").strip(),
        str(getattr(obj, "surname", "") or getattr(obj, "last_name", "")).strip(),
    ]
    full_name = " ".join([p for p in parts if p]).strip()
    if full_name:
        return full_name

    for attr in ("username", "name", "title"):
        value = str(getattr(obj, attr, "") or "").strip()
        if value:
            return value

    return default



def _participant_display_name(participant: ParentChatParticipant) -> str:
    if participant.parent:
        return _safe_full_name(participant.parent, "Mzazi")
    if participant.staff:
        return _safe_full_name(participant.staff, "Staff")
    if participant.user:
        return _safe_full_name(participant.user, "User")
    return "Participant"



def _message_preview(message: ParentChatMessage) -> str:
    body = (message.body or "").strip()
    if body:
        return body[:180]

    first_attachment = message.attachments.order_by("created_at", "id").first()
    if first_attachment:
        try:
            kind_label = first_attachment.get_kind_display()
        except Exception:
            kind_label = first_attachment.kind
        return f"[{kind_label}]"
    return "Ujumbe mpya."



def _serialize_attachment(attachment) -> dict[str, Any]:
    file_obj = getattr(attachment, "file", None)
    file_url = ""
    if file_obj:
        try:
            file_url = file_obj.url
        except Exception:
            file_url = ""

    return {
        "id": attachment.id,
        "kind": attachment.kind,
        "kind_label": attachment.get_kind_display(),
        "name": attachment.original_name or getattr(file_obj, "name", ""),
        "url": file_url,
        "size_bytes": attachment.size_bytes,
        "mime_type": attachment.mime_type,
        "duration_seconds": attachment.duration_seconds,
        "width": attachment.width,
        "height": attachment.height,
        "created_at": attachment.created_at.isoformat() if attachment.created_at else None,
    }



def _serialize_reply_stub(message: Optional[ParentChatMessage]) -> Optional[dict[str, Any]]:
    if not message:
        return None

    return {
        "id": message.id,
        "body": (message.body or "")[:160],
        "message_type": message.message_type,
        "sender_role": message.sender_role,
        "created_at": message.created_at.isoformat() if message.created_at else None,
    }



def _participant_is_message_sender(
    participant: ParentChatParticipant,
    message: ParentChatMessage,
) -> bool:
    return any(
        [
            bool(participant.parent_id and participant.parent_id == message.sender_parent_id),
            bool(participant.staff_id and participant.staff_id == message.sender_staff_id),
            bool(participant.user_id and participant.user_id == message.sender_user_id),
        ]
    )



def _message_delivery_state(
    message: ParentChatMessage,
    *,
    me_participant: Optional[ParentChatParticipant] = None,
) -> dict[str, Any]:
    delivered_count = getattr(message, "delivered_count_cache", 0) or 0
    seen_count = getattr(message, "seen_count_cache", 0) or 0

    state = "sent"
    if me_participant and _participant_is_message_sender(me_participant, message):
        if seen_count > 0:
            state = "seen"
        elif delivered_count > 0:
            state = "delivered"

    return {
        "state": state,
        "delivered_count": delivered_count,
        "seen_count": seen_count,
        "seen_by_all": message.is_seen_by_all_other_active_participants(),
    }



def _serialize_message(
    message: ParentChatMessage,
    *,
    me_participant: Optional[ParentChatParticipant] = None,
) -> dict[str, Any]:
    sender_name = "System"
    if message.sender_parent:
        sender_name = _safe_full_name(message.sender_parent, "Mzazi")
    elif message.sender_staff:
        sender_name = _safe_full_name(message.sender_staff, "Staff")
    elif message.sender_user:
        sender_name = _safe_full_name(message.sender_user, "User")

    attachments = [
        _serialize_attachment(item)
        for item in message.attachments.all().order_by("created_at", "id")
    ]

    return {
        "id": message.id,
        "room_id": message.room_id,
        "body": message.body or "",
        "message_type": message.message_type,
        "sender_role": message.sender_role,
        "sender_name": sender_name,
        "sender_user_id": message.sender_user_id,
        "sender_parent_id": message.sender_parent_id,
        "sender_staff_id": message.sender_staff_id,
        "is_internal_note": message.is_internal_note,
        "is_system_message": message.is_system_message,
        "client_uid": message.client_uid or "",
        "metadata": message.metadata or {},
        "attachments": attachments,
        "reply_to": _serialize_reply_stub(message.reply_to),
        "created_at": message.created_at.isoformat() if message.created_at else None,
        "updated_at": message.updated_at.isoformat() if message.updated_at else None,
        "edited_at": message.edited_at.isoformat() if message.edited_at else None,
        "delivery": _message_delivery_state(message, me_participant=me_participant),
    }



def _serialize_notification(notification: ParentNotification) -> dict[str, Any]:
    return {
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
        "payload": notification.payload or {},
        "is_read": notification.is_read,
        "created_at": notification.created_at.isoformat() if notification.created_at else None,
    }



def _group_names_for_identity(*, user_id=None, parent_id=None, staff_id=None) -> list[str]:
    groups: list[str] = []
    if user_id:
        groups.append(f"parent_user_{user_id}")
    if parent_id:
        groups.append(f"parent_profile_{parent_id}")
    if staff_id:
        groups.append(f"parent_staff_{staff_id}")
    return sorted(set(groups))



def _resolve_parent_for_user_sync(user_id: int):
    return ParentUser.objects.filter(pk=user_id).first()



def _resolve_user_for_parent_sync(parent_id: Optional[int]):
    if not parent_id:
        return None

    parent = ParentUser.objects.filter(pk=parent_id).first()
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



def _resolve_staffs_for_user_sync(user_id: int) -> list[Staff]:
    user = User.objects.filter(pk=user_id).first()
    if not user:
        return []

    staff_list: list[Staff] = []

    direct_staff = getattr(user, "staff", None)
    if isinstance(direct_staff, Staff):
        staff_list.append(direct_staff)

    for attr in STAFF_ROLE_ATTRS:
        role_obj = getattr(user, attr, None)
        staff = getattr(role_obj, "staff", None)
        if isinstance(staff, Staff):
            staff_list.append(staff)

    unique: dict[int, Staff] = {
        staff.id: staff for staff in staff_list if getattr(staff, "id", None)
    }
    return list(unique.values())



def _staff_ids_for_user_sync(user_id: int) -> list[int]:
    return sorted({staff.id for staff in _resolve_staffs_for_user_sync(user_id)})



def _resolve_user_for_staff_sync(staff_id: Optional[int]):
    if not staff_id:
        return None

    staff = Staff.objects.filter(pk=staff_id).first()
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



def _identity_query_for_user(user_id: int):
    parent = _resolve_parent_for_user_sync(user_id)
    staff_ids = _staff_ids_for_user_sync(user_id)

    query = models.Q(user_id=user_id)
    if parent:
        query |= models.Q(parent_id=parent.id)
    if staff_ids:
        query |= models.Q(staff_id__in=staff_ids)
    return query



def _actor_for_notification_counts(user_id: int):
    parent = _resolve_parent_for_user_sync(user_id)
    if parent is not None:
        return parent
    return User.objects.filter(pk=user_id).first()


# ============================================================
# CHAT CONSUMER
# ============================================================


class ParentChatConsumer(AsyncJsonWebsocketConsumer):
    room_id: Optional[int] = None
    room_group_name: str = ""
    participant_id: Optional[int] = None
    ws_session_key: str = ""

    async def connect(self):
        await aclose_old_connections()

        user = self.scope.get("user")
        if not user or user.is_anonymous:
            await self.close(code=4401)
            return

        try:
            self.room_id = int(self.scope["url_route"]["kwargs"]["room_id"])
        except Exception:
            await self.close(code=4400)
            return

        access = await self._get_room_access(user_id=user.id, room_id=self.room_id)
        if not access:
            await self.close(code=4403)
            return

        self.participant_id = access["participant_id"]
        self.room_group_name = access["room_group_name"]
        self.ws_session_key = f"room-{self.room_id}-user-{user.id}-{timezone.now().timestamp()}"

        await self.channel_layer.group_add(self.room_group_name, self.channel_name)
        await self.accept()

        await self._open_ws_session(
            user_id=user.id,
            room_id=self.room_id,
            session_key=self.ws_session_key,
            channel_name=self.channel_name,
            path=self.scope.get("path", ""),
        )
        await self._set_presence_online(user_id=user.id, room_id=self.room_id)

        state = await self._on_connect_sync(
            participant_id=self.participant_id,
            room_id=self.room_id,
        )

        await self.channel_layer.group_send(
            self.room_group_name,
            {
                "type": "chat.presence",
                "payload": {
                    "type": "chat.presence",
                    "kind": "presence",
                    "room_id": self.room_id,
                    "participant_id": self.participant_id,
                    "status": "online",
                    "timestamp": timezone.now().isoformat(),
                },
            },
        )

        await self.send_json(
            {
                "type": "connection.ok",
                "room": state["room"],
                "participant": state["participant"],
                "counters": state["counters"],
            }
        )

        if state["delivered_event"]:
            await self.channel_layer.group_send(
                self.room_group_name,
                {
                    "type": "chat.delivery",
                    "payload": state["delivered_event"],
                },
            )

    async def disconnect(self, close_code):
        user = self.scope.get("user")

        if self.room_group_name:
            await self.channel_layer.group_discard(self.room_group_name, self.channel_name)

        if user and not user.is_anonymous:
            await self._close_ws_session(user_id=user.id, session_key=self.ws_session_key)
            await self._set_presence_offline_if_needed(user_id=user.id)

        if self.room_group_name and self.participant_id:
            await self.channel_layer.group_send(
                self.room_group_name,
                {
                    "type": "chat.presence",
                    "payload": {
                        "type": "chat.presence",
                        "kind": "presence",
                        "room_id": self.room_id,
                        "participant_id": self.participant_id,
                        "status": "offline",
                        "timestamp": timezone.now().isoformat(),
                    },
                },
            )

    async def receive_json(self, content, **kwargs):
        await aclose_old_connections()

        action = (content.get("action") or "").strip()
        handler = {
            "ping": self._handle_ping,
            "send_message": self._handle_send_message,
            "mark_read": self._handle_mark_read,
            "mark_read_upto": self._handle_mark_read,
            "typing": self._handle_typing,
            "sync_state": self._handle_sync_state,
        }.get(action)

        if not handler:
            await self.send_json({"type": "error", "message": "Action haijatambulika."})
            return

        await handler(content)

    async def _handle_ping(self, content):
        await self.send_json({"type": "pong", "timestamp": timezone.now().isoformat()})

    async def _handle_send_message(self, content):
        body = (content.get("body") or "").strip()
        reply_to_id = content.get("reply_to_id")
        client_uid = (content.get("client_uid") or "").strip()
        metadata = content.get("metadata") or {}

        if not body:
            await self.send_json({"type": "error", "message": "Body ya message inahitajika."})
            return

        created = await self._create_text_message(
            participant_id=self.participant_id,
            room_id=self.room_id,
            body=body,
            reply_to_id=reply_to_id,
            client_uid=client_uid,
            metadata=metadata,
        )
        if not created:
            await self.send_json({"type": "error", "message": "Imeshindikana kutuma message."})
            return

        await self.channel_layer.group_send(
            self.room_group_name,
            {
                "type": "chat.message",
                "payload": created["room_event"],
            },
        )

        await self.send_json(
            {
                "type": "message.accepted",
                "room_id": self.room_id,
                "message_id": created["message_id"],
                "client_uid": created["client_uid"],
            }
        )

    async def _handle_mark_read(self, content):
        message_id = content.get("message_id") or content.get("upto_message_id")
        if not message_id:
            await self.send_json({"type": "error", "message": "message_id inahitajika."})
            return

        try:
            message_id = int(message_id)
        except Exception:
            await self.send_json({"type": "error", "message": "message_id si sahihi."})
            return

        result = await self._mark_read_upto(
            participant_id=self.participant_id,
            room_id=self.room_id,
            message_id=message_id,
        )
        if not result:
            await self.send_json({"type": "error", "message": "Imeshindikana ku-mark read."})
            return

        await self.channel_layer.group_send(
            self.room_group_name,
            {
                "type": "chat.read",
                "payload": result["room_event"],
            },
        )

        await self.send_json(
            {
                "type": "chat.read.ack",
                "room_id": self.room_id,
                "upto_message_id": message_id,
                "cleared_unread": result["cleared_unread"],
            }
        )

    async def _handle_typing(self, content):
        is_typing = bool(content.get("is_typing"))
        await self._touch_participant(self.participant_id)

        await self.channel_layer.group_send(
            self.room_group_name,
            {
                "type": "chat.typing",
                "payload": {
                    "type": "chat.typing",
                    "kind": "typing",
                    "room_id": self.room_id,
                    "participant_id": self.participant_id,
                    "is_typing": is_typing,
                    "timestamp": timezone.now().isoformat(),
                },
            },
        )

    async def _handle_sync_state(self, content):
        state = await self._room_state_snapshot(
            participant_id=self.participant_id,
            room_id=self.room_id,
        )
        await self.send_json({"type": "chat.state", **state})

    async def chat_message(self, event):
        await self.send_json(event["payload"])

    async def chat_delivery(self, event):
        await self.send_json(event["payload"])

    async def chat_read(self, event):
        await self.send_json(event["payload"])

    async def chat_typing(self, event):
        await self.send_json(event["payload"])

    async def chat_presence(self, event):
        await self.send_json(event["payload"])

    @database_sync_to_async
    def _get_room_access(self, *, user_id: int, room_id: int):
        participant = (
            ParentChatParticipant.objects.select_related("room")
            .filter(
                room_id=room_id,
                is_active=True,
                room__is_deleted=False,
            )
            .filter(_identity_query_for_user(user_id))
            .exclude(
                room__status__in=[
                    ParentChatRoom.Status.CLOSED,
                    ParentChatRoom.Status.ARCHIVED,
                ]
            )
            .first()
        )
        if not participant:
            return None

        return {
            "participant_id": participant.id,
            "room_group_name": participant.room.ws_group_name,
        }

    @database_sync_to_async
    def _on_connect_sync(self, *, participant_id: int, room_id: int):
        participant = (
            ParentChatParticipant.objects.select_related("room", "parent", "staff", "user")
            .filter(pk=participant_id, room_id=room_id, is_active=True)
            .first()
        )
        if not participant:
            return {
                "room": {},
                "participant": {},
                "counters": {},
                "delivered_event": None,
            }

        now = timezone.now()
        participant.last_seen_at = now
        participant.save(update_fields=["last_seen_at", "updated_at"])

        undelivered_receipts = list(
            ParentChatMessageReceipt.objects.select_related("message")
            .filter(
                participant=participant,
                is_sender=False,
                delivered_at__isnull=True,
                message__room_id=room_id,
                message__is_deleted=False,
            )
            .order_by("message_id")
        )

        delivered_ids: list[int] = []
        last_message = None

        for receipt in undelivered_receipts:
            receipt.delivered_at = now
            receipt.save(update_fields=["delivered_at", "updated_at"])
            delivered_ids.append(receipt.message_id)
            last_message = receipt.message

        if delivered_ids and last_message is not None:
            participant.last_delivered_at = now
            participant.last_delivered_message = last_message
            participant.save(update_fields=["last_delivered_at", "last_delivered_message", "updated_at"])

        room = participant.room
        participant_unread = room_unread_count_for_participant(participant)

        room_payload = {
            "id": room.id,
            "title": room.title or room.get_room_type_display(),
            "room_type": room.room_type,
            "status": room.status,
            "route_target": room.route_target,
            "last_message_at": room.last_message_at.isoformat() if room.last_message_at else None,
            "last_message_text": room.last_message_text or "",
            "student_id": room.student_id,
            "subject_id": room.subject_id,
            "exam_window_id": room.exam_window_id,
            "participant_count": room.participant_count,
        }

        participant_payload = {
            "id": participant.id,
            "role": participant.role,
            "display_name": _participant_display_name(participant),
            "can_send": participant.can_send,
            "can_upload": participant.can_upload,
            "can_moderate": participant.can_moderate,
            "is_muted": participant.is_muted,
            "unread_count": participant_unread,
        }

        actor = _actor_for_notification_counts(
            participant.user_id or _resolve_user_for_parent_sync(participant.parent_id).id if _resolve_user_for_parent_sync(participant.parent_id) else None
        ) if (participant.user_id or participant.parent_id) else None

        if actor is not None:
            counters = {
                "notification_unread": int(notification_unread_count_for_parent(actor) or 0),
                "chat_unread": int(chat_unread_count_for_parent(actor) or 0),
                "challenge_unread": int(challenge_unread_notification_count_for_parent(actor) or 0),
                "announcement_unread": int(announcement_unread_count_for_parent(actor) or 0),
                "forum_unread": int(forum_unread_count_for_parent(actor) or 0),
            }
        else:
            counters = {
                "notification_unread": 0,
                "chat_unread": 0,
                "challenge_unread": 0,
                "announcement_unread": 0,
                "forum_unread": 0,
            }

        delivered_event = None
        if delivered_ids:
            delivered_event = {
                "type": "chat.delivery",
                "kind": "delivery",
                "room_id": room_id,
                "participant_id": participant.id,
                "message_ids": delivered_ids,
                "timestamp": now.isoformat(),
            }

        return {
            "room": room_payload,
            "participant": participant_payload,
            "counters": counters,
            "delivered_event": delivered_event,
        }

    @database_sync_to_async
    def _create_text_message(
        self,
        *,
        participant_id: int,
        room_id: int,
        body: str,
        reply_to_id=None,
        client_uid: str = "",
        metadata: Optional[dict] = None,
    ):
        participant = (
            ParentChatParticipant.objects.select_related("room", "user", "parent", "staff")
            .filter(pk=participant_id, room_id=room_id, is_active=True)
            .first()
        )
        if not participant:
            return None

        room = participant.room
        reply_to = None
        if reply_to_id:
            reply_to = ParentChatMessage.objects.filter(
                pk=reply_to_id,
                room_id=room_id,
                is_deleted=False,
            ).first()

        cleaned_data = {"is_internal_note": False}
        result = send_chat_message(
            room=room,
            sender_participant=participant,
            body=body,
            cleaned_data=cleaned_data,
            uploaded_by=participant.user,
            reply_to=reply_to,
            client_uid=client_uid,
        )

        message = (
            ParentChatMessage.objects.select_related("reply_to")
            .prefetch_related("attachments")
            .get(pk=result.message.pk)
        )
        if metadata:
            message.metadata = {**(message.metadata or {}), **metadata}
            message.save(update_fields=["metadata", "updated_at"])

        return {
            "message_id": message.id,
            "client_uid": message.client_uid or client_uid,
            "room_event": {
                "type": "chat.message",
                "kind": "message",
                "room_id": room.id,
                "message": _serialize_message(message, me_participant=participant),
            },
        }

    @database_sync_to_async
    def _mark_read_upto(self, *, participant_id: int, room_id: int, message_id: int):
        participant = (
            ParentChatParticipant.objects.select_related("room")
            .filter(pk=participant_id, room_id=room_id, is_active=True)
            .first()
        )
        if not participant:
            return None

        room = participant.room
        message = ParentChatMessage.objects.filter(
            pk=message_id,
            room_id=room_id,
            is_deleted=False,
        ).first()
        if not message:
            return None

        result = mark_room_read_upto(
            participant=participant,
            room=room,
            message=message,
        )

        refreshed = ParentChatParticipant.objects.get(pk=participant.pk)
        return {
            "cleared_unread": result.cleared_notifications,
            "room_event": {
                "type": "chat.read",
                "kind": "read",
                "room_id": room_id,
                "participant_id": refreshed.id,
                "upto_message_id": message_id,
                "unread_count": room_unread_count_for_participant(refreshed),
                "timestamp": timezone.now().isoformat(),
            },
        }

    @database_sync_to_async
    def _touch_participant(self, participant_id: int):
        ParentChatParticipant.objects.filter(pk=participant_id).update(
            last_seen_at=timezone.now(),
            updated_at=timezone.now(),
        )

    @database_sync_to_async
    def _room_state_snapshot(self, *, participant_id: int, room_id: int):
        participant = (
            ParentChatParticipant.objects.select_related("room", "parent", "staff", "user")
            .filter(pk=participant_id, room_id=room_id, is_active=True)
            .first()
        )
        if not participant:
            return {"room": {}, "participant": {}, "messages": []}

        room = participant.room
        messages_qs = (
            ParentChatMessage.objects.filter(room=room, is_deleted=False)
            .select_related("reply_to", "sender_user", "sender_parent", "sender_staff")
            .prefetch_related("attachments")
            .order_by("-id")[:30]
        )
        messages_payload = [
            _serialize_message(item, me_participant=participant)
            for item in reversed(list(messages_qs))
        ]

        return {
            "room": {
                "id": room.id,
                "title": room.title or room.get_room_type_display(),
                "room_type": room.room_type,
                "status": room.status,
                "route_target": room.route_target,
                "participant_count": room.participant_count,
                "last_message_at": room.last_message_at.isoformat() if room.last_message_at else None,
            },
            "participant": {
                "id": participant.id,
                "role": participant.role,
                "display_name": _participant_display_name(participant),
                "unread_count": room_unread_count_for_participant(participant),
            },
            "messages": messages_payload,
        }

    @database_sync_to_async
    def _open_ws_session(
        self,
        *,
        user_id: int,
        room_id: Optional[int],
        session_key: str,
        channel_name: str,
        path: str,
    ):
        ParentWebSocketSession.objects.create(
            user_id=user_id,
            room_id=room_id,
            session_key=session_key,
            channel_name=channel_name,
            path=path or "",
            connected_at=timezone.now(),
            is_active=True,
        )

    @database_sync_to_async
    def _close_ws_session(self, *, user_id: int, session_key: str):
        ParentWebSocketSession.objects.filter(
            user_id=user_id,
            session_key=session_key,
            is_active=True,
        ).update(
            is_active=False,
            disconnected_at=timezone.now(),
        )

    @database_sync_to_async
    def _set_presence_online(self, *, user_id: int, room_id: Optional[int]):
        parent = _resolve_parent_for_user_sync(user_id)
        staffs = _resolve_staffs_for_user_sync(user_id)
        staff = staffs[0] if staffs else None

        presence, _ = ParentPresence.objects.get_or_create(
            user_id=user_id,
            defaults={
                "parent": parent,
                "staff": staff,
                "status": ParentPresence.Status.ONLINE,
                "active_room_id": room_id,
                "active_connections": 1,
                "last_seen_at": timezone.now(),
            },
        )

        if presence.pk:
            presence.parent = presence.parent or parent
            presence.staff = presence.staff or staff
            presence.status = ParentPresence.Status.ONLINE
            presence.active_room_id = room_id
            presence.active_connections = max(1, int(presence.active_connections or 0) + 1)
            presence.last_seen_at = timezone.now()
            presence.save()

    @database_sync_to_async
    def _set_presence_offline_if_needed(self, *, user_id: int):
        active_count = ParentWebSocketSession.objects.filter(user_id=user_id, is_active=True).count()
        presence = ParentPresence.objects.filter(user_id=user_id).first()
        if not presence:
            return

        presence.active_connections = active_count
        presence.last_seen_at = timezone.now()
        if active_count <= 0:
            presence.status = ParentPresence.Status.OFFLINE
            presence.active_room = None
        presence.save()


# ============================================================
# NOTIFICATION CONSUMER
# ============================================================


class ParentNotificationConsumer(AsyncJsonWebsocketConsumer):
    groups_joined: list[str]
    ws_session_key: str = ""

    async def connect(self):
        await aclose_old_connections()

        user = self.scope.get("user")
        if not user or user.is_anonymous:
            await self.close(code=4401)
            return

        identity = await self._resolve_identity_groups(user.id)
        self.groups_joined = identity["groups"]
        if not self.groups_joined:
            await self.close(code=4403)
            return

        self.ws_session_key = f"notify-user-{user.id}-{timezone.now().timestamp()}"

        for group_name in self.groups_joined:
            await self.channel_layer.group_add(group_name, self.channel_name)

        await self.accept()
        await self._open_ws_session(
            user_id=user.id,
            session_key=self.ws_session_key,
            channel_name=self.channel_name,
            path=self.scope.get("path", ""),
        )
        await self._set_presence_online(user_id=user.id)

        initial = await self._initial_notification_state(user.id)
        await self.send_json({"type": "connection.ok", **initial})

    async def disconnect(self, close_code):
        user = self.scope.get("user")

        for group_name in getattr(self, "groups_joined", []):
            await self.channel_layer.group_discard(group_name, self.channel_name)

        if user and not user.is_anonymous:
            await self._close_ws_session(user_id=user.id, session_key=self.ws_session_key)
            await self._set_presence_offline_if_needed(user_id=user.id)

    async def receive_json(self, content, **kwargs):
        await aclose_old_connections()

        action = (content.get("action") or "").strip()
        if action == "ping":
            await self.send_json({"type": "pong", "timestamp": timezone.now().isoformat()})
            return
        if action == "mark_read":
            await self._handle_mark_read(content)
            return
        if action == "mark_all_read":
            await self._handle_mark_all_read(content)
            return
        if action == "sync_state":
            await self._handle_sync_state()
            return

        await self.send_json({"type": "error", "message": "Action haijatambulika."})

    async def _handle_mark_read(self, content):
        notification_id = content.get("notification_id")
        if not notification_id:
            await self.send_json({"type": "error", "message": "notification_id inahitajika."})
            return

        try:
            notification_id = int(notification_id)
        except Exception:
            await self.send_json({"type": "error", "message": "notification_id si sahihi."})
            return

        user = self.scope.get("user")
        result = await self._mark_notification_read(user.id, notification_id)
        if not result:
            await self.send_json({"type": "error", "message": "Notification haijapatikana."})
            return

        await self.send_json({"type": "notification.read.ack", **result})

    async def _handle_mark_all_read(self, content):
        user = self.scope.get("user")
        result = await self._mark_all_notifications_read(user.id)
        await self.send_json({"type": "notification.mark_all_read.ack", **result})

    async def _handle_sync_state(self):
        user = self.scope.get("user")
        initial = await self._initial_notification_state(user.id)
        await self.send_json({"type": "notification.state", **initial})

    async def notification_push(self, event):
        await self.send_json(event["payload"])

    @database_sync_to_async
    def _resolve_identity_groups(self, user_id: int):
        parent = _resolve_parent_for_user_sync(user_id)
        staff_ids = _staff_ids_for_user_sync(user_id)
        return {
            "groups": _group_names_for_identity(
                user_id=user_id,
                parent_id=getattr(parent, "id", None),
                staff_id=staff_ids[0] if staff_ids else None,
            )
        }

    @database_sync_to_async
    def _initial_notification_state(self, user_id: int):
        actor = _actor_for_notification_counts(user_id)
        notifications = []
        unread_total = 0
        chat_unread = 0
        challenge_unread = 0
        announcement_unread = 0
        forum_unread = 0

        if actor is not None:
            notifications_qs = actionable_notifications_qs(actor)[:20]
            notifications = [_serialize_notification(item) for item in notifications_qs]
            unread_total = int(notification_unread_count_for_parent(actor) or 0)
            chat_unread = int(chat_unread_count_for_parent(actor) or 0)
            challenge_unread = int(challenge_unread_notification_count_for_parent(actor) or 0)
            announcement_unread = int(announcement_unread_count_for_parent(actor) or 0)
            forum_unread = int(forum_unread_count_for_parent(actor) or 0)

        return {
            "notifications": notifications,
            "counts": {
                "notification_unread": unread_total,
                "chat_unread": chat_unread,
                "challenge_unread": challenge_unread,
                "announcement_unread": announcement_unread,
                "forum_unread": forum_unread,
            },
        }

    @database_sync_to_async
    def _mark_notification_read(self, user_id: int, notification_id: int):
        query = _identity_query_for_user(user_id)
        notification = ParentNotification.objects.filter(query, pk=notification_id).first()
        if not notification:
            return None

        if not notification.is_read:
            notification.mark_as_read()

        actor = _actor_for_notification_counts(user_id)
        if actor is None:
            counts = {
                "notification_unread": 0,
                "chat_unread": 0,
                "challenge_unread": 0,
                "announcement_unread": 0,
                "forum_unread": 0,
            }
        else:
            counts = {
                "notification_unread": int(notification_unread_count_for_parent(actor) or 0),
                "chat_unread": int(chat_unread_count_for_parent(actor) or 0),
                "challenge_unread": int(challenge_unread_notification_count_for_parent(actor) or 0),
                "announcement_unread": int(announcement_unread_count_for_parent(actor) or 0),
                "forum_unread": int(forum_unread_count_for_parent(actor) or 0),
            }

        return {
            "notification_id": notification.id,
            "read_at": notification.read_at.isoformat() if notification.read_at else None,
            "counts": counts,
        }

    @database_sync_to_async
    def _mark_all_notifications_read(self, user_id: int):
        query = _identity_query_for_user(user_id)
        now = timezone.now()
        ParentNotification.objects.filter(query, is_read=False).update(
            is_read=True,
            read_at=now,
            cleared_from_counter_at=now,
            delivery_state=ParentNotification.DeliveryState.READ,
        )

        actor = _actor_for_notification_counts(user_id)
        if actor is None:
            counts = {
                "notification_unread": 0,
                "chat_unread": 0,
                "challenge_unread": 0,
                "announcement_unread": 0,
                "forum_unread": 0,
            }
        else:
            counts = {
                "notification_unread": int(notification_unread_count_for_parent(actor) or 0),
                "chat_unread": int(chat_unread_count_for_parent(actor) or 0),
                "challenge_unread": int(challenge_unread_notification_count_for_parent(actor) or 0),
                "announcement_unread": int(announcement_unread_count_for_parent(actor) or 0),
                "forum_unread": int(forum_unread_count_for_parent(actor) or 0),
            }

        return {"read_at": now.isoformat(), "counts": counts}

    @database_sync_to_async
    def _open_ws_session(self, *, user_id: int, session_key: str, channel_name: str, path: str):
        ParentWebSocketSession.objects.create(
            user_id=user_id,
            room_id=None,
            session_key=session_key,
            channel_name=channel_name,
            path=path or "",
            connected_at=timezone.now(),
            is_active=True,
        )

    @database_sync_to_async
    def _close_ws_session(self, *, user_id: int, session_key: str):
        ParentWebSocketSession.objects.filter(
            user_id=user_id,
            session_key=session_key,
            is_active=True,
        ).update(
            is_active=False,
            disconnected_at=timezone.now(),
        )

    @database_sync_to_async
    def _set_presence_online(self, *, user_id: int):
        parent = _resolve_parent_for_user_sync(user_id)
        staffs = _resolve_staffs_for_user_sync(user_id)
        staff = staffs[0] if staffs else None

        presence, _ = ParentPresence.objects.get_or_create(
            user_id=user_id,
            defaults={
                "parent": parent,
                "staff": staff,
                "status": ParentPresence.Status.ONLINE,
                "active_room": None,
                "active_connections": 1,
                "last_seen_at": timezone.now(),
            },
        )

        if presence.pk:
            presence.parent = presence.parent or parent
            presence.staff = presence.staff or staff
            presence.status = ParentPresence.Status.ONLINE
            presence.active_connections = max(1, int(presence.active_connections or 0) + 1)
            presence.last_seen_at = timezone.now()
            presence.save()

    @database_sync_to_async
    def _set_presence_offline_if_needed(self, *, user_id: int):
        active_count = ParentWebSocketSession.objects.filter(user_id=user_id, is_active=True).count()
        presence = ParentPresence.objects.filter(user_id=user_id).first()
        if not presence:
            return

        presence.active_connections = active_count
        presence.last_seen_at = timezone.now()
        if active_count <= 0:
            presence.status = ParentPresence.Status.OFFLINE
            presence.active_room = None
        presence.save()
