from __future__ import annotations

from typing import Optional

from django.db.models import Q, QuerySet
from django.urls import NoReverseMatch, reverse

from accounts.models import ParentUser
from apps.students.models import Student

try:
    from apps.result.models import ExamWindow, ResultAggregate, TeachingAssignment, WindowStatus
except Exception:  # pragma: no cover
    ExamWindow = None  # type: ignore
    ResultAggregate = None  # type: ignore
    TeachingAssignment = None  # type: ignore
    WindowStatus = None  # type: ignore

from .models import (
    ParentAnnouncementRecipient,
    ParentChallengeCase,
    ParentChatMessage,
    ParentChatParticipant,
    ParentChatRoom,
    ParentForum,
    ParentForumReply,
    ParentForumTopic,
    ParentNotification,
)


# ============================================================
# SMALL HELPERS
# ============================================================


def _trim(value) -> str:
    return (value or "").strip()



def _safe_name(obj, default: str = "") -> str:
    if obj is None:
        return default

    for attr in ("name", "title", "username"):
        value = getattr(obj, attr, None)
        if value:
            return str(value).strip()

    parts = [
        str(getattr(obj, "firstname", "") or getattr(obj, "first_name", "")).strip(),
        str(getattr(obj, "middle_name", "") or "").strip(),
        str(getattr(obj, "surname", "") or getattr(obj, "last_name", "")).strip(),
    ]
    full_name = " ".join([p for p in parts if p]).strip()
    return full_name or default



def safe_reverse(name: str, **kwargs) -> str:
    try:
        return reverse(name, kwargs=kwargs) if kwargs else reverse(name)
    except NoReverseMatch:
        return ""



def _user_pk(user) -> Optional[int]:
    return getattr(user, "pk", None) if user is not None else None



def _int(value) -> int:
    try:
        return int(value or 0)
    except Exception:
        return 0


# ============================================================
# PARENT / STUDENT RESOLUTION
# ============================================================


def get_parent_profile(user) -> Optional[ParentUser]:
    if not user or not getattr(user, "is_authenticated", False):
        return None

    if isinstance(user, ParentUser):
        return user

    try:
        parent = ParentUser.objects.filter(pk=user.pk).first()
        if parent is not None:
            return parent
    except Exception:
        pass

    for attr in ("parentuser", "parent_profile", "parent"):
        try:
            parent = getattr(user, attr, None)
            if isinstance(parent, ParentUser):
                return parent
        except Exception:
            continue

    return None



def _student_parent_match_q(parent: ParentUser) -> Q:
    query = Q()
    parent_id = getattr(parent, "id", None)
    if not parent_id:
        return query

    for field_name in ("parent", "parentuser", "parent_user"):
        try:
            Student._meta.get_field(field_name)
            query |= Q(**{field_name: parent})
        except Exception:
            pass

    for field_name in ("parents", "parent_users"):
        try:
            Student._meta.get_field(field_name)
            query |= Q(**{f"{field_name}__id": parent_id})
        except Exception:
            pass

    return query



def get_parent_students(parent: Optional[ParentUser]) -> QuerySet[Student]:
    if not parent:
        return Student.objects.none()

    query = _student_parent_match_q(parent)
    if not query:
        return Student.objects.none()

    try:
        return Student.objects.filter(query).select_related("current_class").distinct()
    except Exception:
        return Student.objects.filter(query).distinct()



def get_first_parent_student(parent: Optional[ParentUser]) -> Optional[Student]:
    try:
        return get_parent_students(parent).order_by("id").first()
    except Exception:
        return None



def parent_owns_student(parent: Optional[ParentUser], student: Optional[Student]) -> bool:
    if not parent or not student:
        return False
    try:
        return get_parent_students(parent).filter(pk=student.pk).exists()
    except Exception:
        return False



def student_display_name(student: Optional[Student]) -> str:
    if not student:
        return ""

    for attr in ("full_name", "name"):
        value = getattr(student, attr, None)
        if value:
            try:
                resolved = value() if callable(value) else value
                resolved = str(resolved).strip()
                if resolved:
                    return resolved
            except Exception:
                pass

    parts = [
        str(getattr(student, "firstname", "") or getattr(student, "first_name", "")).strip(),
        str(getattr(student, "middle_name", "") or "").strip(),
        str(getattr(student, "surname", "") or getattr(student, "last_name", "")).strip(),
    ]
    full = " ".join([p for p in parts if p]).strip()
    if full:
        return full

    reg_no = getattr(student, "registration_number", "") or getattr(student, "reg_no", "")
    if reg_no:
        return str(reg_no).strip()

    return str(student)



def classmates_for_student(student: Optional[Student], include_self: bool = False) -> QuerySet[Student]:
    if not student:
        return Student.objects.none()

    student_class = getattr(student, "current_class", None)
    if not student_class:
        return Student.objects.none()

    qs = Student.objects.filter(current_class=student_class)
    if not include_self:
        qs = qs.exclude(pk=student.pk)
    return qs.order_by("id")


# ============================================================
# SUBJECT / TEACHER HELPERS
# ============================================================


def student_subjects(student: Optional[Student]):
    if not student:
        return []

    student_class = getattr(student, "current_class", None)
    if not student_class:
        return []

    rel = getattr(student_class, "subjects", None)
    if rel is not None and hasattr(rel, "all"):
        try:
            return rel.all().order_by("name")
        except Exception:
            try:
                return rel.all()
            except Exception:
                return []

    return []



def subject_teachers_for_student(student: Optional[Student], subject=None):
    if TeachingAssignment is None or not student:
        return []

    student_class = getattr(student, "current_class", None)
    if not student_class:
        return []

    qs = TeachingAssignment.objects.all()

    for field_name, value in (("student_class", student_class), ("subject", subject)):
        if value is None:
            continue
        try:
            qs = qs.filter(**{field_name: value})
        except Exception:
            pass

    try:
        return qs.select_related("staff", "subject", "student_class").order_by("subject__name", "-id")
    except Exception:
        try:
            return qs.select_related("staff").order_by("-id")
        except Exception:
            return qs.order_by("-id")


# ============================================================
# RESULTS / WINDOWS
# ============================================================


def published_windows_for_student(student: Optional[Student]):
    if ExamWindow is None or ResultAggregate is None or not student:
        return ExamWindow.objects.none() if ExamWindow is not None else []

    window_ids = ResultAggregate.objects.filter(student=student)
    if WindowStatus is not None:
        try:
            window_ids = window_ids.filter(window__status=WindowStatus.PUBLISHED)
        except Exception:
            window_ids = window_ids.filter(window__status="published")
    else:
        try:
            window_ids = window_ids.filter(window__status="published")
        except Exception:
            pass

    ids = list(window_ids.values_list("window_id", flat=True).distinct())
    try:
        return ExamWindow.objects.filter(pk__in=ids).order_by("-id")
    except Exception:
        return ExamWindow.objects.none()


# ============================================================
# CHAT QUERYSETS / ACCESS
# ============================================================


def parent_chat_rooms_qs(parent: Optional[ParentUser], student: Optional[Student] = None):
    if not parent:
        return ParentChatRoom.objects.none()

    qs = (
        ParentChatRoom.objects.filter(
            is_deleted=False,
            participants__parent=parent,
            participants__is_active=True,
        )
        .distinct()
        .select_related(
            "student",
            "student_class",
            "subject",
            "exam_window",
            "assigned_staff",
            "parent_owner",
            "last_message",
        )
        .prefetch_related("participants")
    )

    if student is not None:
        current_class = getattr(student, "current_class", None)
        qs = qs.filter(Q(student=student) | Q(student__isnull=True, student_class=current_class))

    return qs.order_by("-last_message_at", "-id")



def parent_chat_messages_qs(room: ParentChatRoom):
    return (
        ParentChatMessage.objects.filter(room=room, is_deleted=False)
        .select_related("sender_user", "sender_parent", "sender_staff", "reply_to")
        .prefetch_related("attachments")
        .order_by("created_at", "id")
    )



def get_parent_participant_for_room(room: ParentChatRoom, parent: Optional[ParentUser]) -> Optional[ParentChatParticipant]:
    if not room or not parent:
        return None
    try:
        return room.participants.select_related("user", "parent", "staff").filter(
            parent=parent,
            is_active=True,
        ).first()
    except Exception:
        return ParentChatParticipant.objects.filter(room=room, parent=parent, is_active=True).first()



def room_unread_count_for_participant(participant: Optional[ParentChatParticipant]) -> int:
    if not participant:
        return 0

    try:
        last_read_id = getattr(participant, "last_read_message_id", None) or 0
        sender_filters = Q(sender_parent_id=participant.parent_id)
        if participant.staff_id:
            sender_filters |= Q(sender_staff_id=participant.staff_id)
        if participant.user_id:
            sender_filters |= Q(sender_user_id=participant.user_id)

        return ParentChatMessage.objects.filter(
            room_id=participant.room_id,
            is_deleted=False,
            id__gt=last_read_id,
        ).exclude(sender_filters).count()
    except Exception:
        try:
            return _int(participant.unread_count)
        except Exception:
            return 0



def room_display_title(room: Optional[ParentChatRoom], parent: Optional[ParentUser] = None) -> str:
    if not room:
        return "Chat"

    title = _trim(getattr(room, "title", ""))
    if title:
        return title

    if room.room_type == ParentChatRoom.RoomType.PARENT_PARENT_PRIVATE:
        others = room.participants.filter(is_active=True)
        if parent is not None:
            others = others.exclude(parent=parent)
        other = others.select_related("parent", "staff", "user").first()
        if other is not None:
            return _safe_name(other.parent or other.staff or other.user, "Private Chat")
        return "Private Chat"

    if room.room_type == ParentChatRoom.RoomType.CHALLENGE:
        return f"Challenge • {_safe_name(room.subject, 'General')}"

    if room.room_type == ParentChatRoom.RoomType.PARENT_SCHOOL_PRIVATE:
        bits = ["Shule"]
        if room.subject:
            bits.append(_safe_name(room.subject))
        elif room.route_target:
            bits.append(room.get_route_target_display())
        return " • ".join([b for b in bits if b])

    if room.room_type == ParentChatRoom.RoomType.CLASS_GROUP:
        return f"Class Group • {_safe_name(room.student_class, 'Class')}"

    if room.room_type == ParentChatRoom.RoomType.SUBJECT_GROUP:
        return f"Subject Group • {_safe_name(room.subject, 'Subject')}"

    return room.get_room_type_display()



def chat_unread_count_for_parent(parent: Optional[ParentUser]) -> int:
    if not parent:
        return 0

    total = 0
    for participant in ParentChatParticipant.objects.filter(parent=parent, is_active=True).only(
        "room_id",
        "parent_id",
        "staff_id",
        "user_id",
        "last_read_message_id",
        "unread_count",
    ):
        total += room_unread_count_for_participant(participant)
    return total


# ============================================================
# CHALLENGES
# ============================================================


def parent_challenges_qs(parent: Optional[ParentUser]):
    if not parent:
        return ParentChallengeCase.objects.none()

    return (
        ParentChallengeCase.objects.filter(parent=parent, is_deleted=False)
        .select_related(
            "student",
            "student_class",
            "subject",
            "exam_window",
            "assigned_staff",
            "chat_room",
        )
        .order_by("-opened_at", "-id")
    )



def challenge_unread_notification_count_for_parent(parent: Optional[ParentUser]) -> int:
    if not parent:
        return 0
    return parent_notifications_qs(parent, unread_only=True).filter(
        category=ParentNotification.Category.CHALLENGE_UPDATE
    ).count()


# ============================================================
# FORUMS
# ============================================================


def _visible_class_ids_for_parent(parent: Optional[ParentUser]) -> list[int]:
    class_ids = set()
    for student in get_parent_students(parent):
        class_id = getattr(student, "current_class_id", None)
        if class_id:
            class_ids.add(class_id)
    return sorted(class_ids)



def parent_visible_forums_qs(parent: Optional[ParentUser]):
    if not parent:
        return ParentForum.objects.none()

    class_ids = _visible_class_ids_for_parent(parent)
    if not class_ids:
        return ParentForum.objects.none()

    qs = ParentForum.objects.filter(
        is_deleted=False,
        is_active=True,
        is_archived=False,
    ).filter(Q(student_class_id__in=class_ids) | Q(student_class__isnull=True))

    return qs.select_related("student_class", "subject", "academic_forum").order_by(
        "student_class__name", "subject__name", "-id"
    )



def parent_visible_forum_topics_qs(parent: Optional[ParentUser]):
    forums_qs = parent_visible_forums_qs(parent)
    forum_ids = list(forums_qs.values_list("id", flat=True))
    if not forum_ids:
        return ParentForumTopic.objects.none()

    return (
        ParentForumTopic.objects.filter(
            forum_id__in=forum_ids,
            is_deleted=False,
            is_active=True,
            is_hidden=False,
        )
        .select_related("forum", "forum__student_class", "forum__subject", "created_by_parent", "created_by")
        .prefetch_related("replies")
        .order_by("-is_pinned", "-last_activity_at", "-id")
    )



def parent_forum_replies_qs(topic: ParentForumTopic):
    return (
        ParentForumReply.objects.filter(topic=topic, is_deleted=False, is_hidden=False)
        .select_related("sender", "sender_parent", "sender_staff")
        .order_by("created_at", "id")
    )



def forum_unread_count_for_parent(parent: Optional[ParentUser]) -> int:
    if not parent:
        return 0

    topics = parent_visible_forum_topics_qs(parent)
    return parent_notifications_qs(parent, unread_only=True).filter(
        category=ParentNotification.Category.FORUM_REPLY,
        forum_topic_id__in=list(topics.values_list("id", flat=True)),
    ).count()


# ============================================================
# ANNOUNCEMENTS
# ============================================================


def parent_announcement_recipients_qs(parent: Optional[ParentUser]):
    if not parent:
        return ParentAnnouncementRecipient.objects.none()

    return (
        ParentAnnouncementRecipient.objects.filter(parent=parent)
        .select_related(
            "announcement",
            "announcement__student_class",
            "announcement__subject",
            "announcement__student",
            "announcement__target_parent",
        )
        .order_by("-announcement__pinned", "-announcement__publish_from", "-id")
    )



def announcement_unread_count_for_parent(parent: Optional[ParentUser]) -> int:
    if not parent:
        return 0
    return parent_announcement_recipients_qs(parent).filter(is_read=False).count()


# ============================================================
# NOTIFICATIONS
# ============================================================


def parent_notifications_qs(parent: Optional[ParentUser], unread_only: bool = False):
    if not parent:
        return ParentNotification.objects.none()

    user_id = getattr(parent, "pk", None)
    qs = ParentNotification.objects.filter(
        Q(recipient_parent=parent) | Q(recipient_user_id=user_id)
    ).select_related(
        "room",
        "message",
        "challenge_case",
        "announcement",
        "forum_topic",
        "recipient_participant",
    ).order_by("-created_at", "-id")

    if unread_only:
        qs = qs.filter(is_read=False)
    return qs



def actionable_notifications_qs(actor) -> QuerySet[ParentNotification]:
    if actor is None:
        return ParentNotification.objects.none()

    if isinstance(actor, ParentUser):
        return parent_notifications_qs(actor)

    user_id = _user_pk(actor)
    if not user_id:
        return ParentNotification.objects.none()

    parent = get_parent_profile(actor)
    staff_q = Q()
    for attr in ("staff",):
        staff_obj = getattr(actor, attr, None)
        if getattr(staff_obj, "pk", None):
            staff_q |= Q(recipient_staff=staff_obj)

    for attr in ("teacheruser", "academicuser", "headteacheruser", "bursoruser", "secretaryuser"):
        role_obj = getattr(actor, attr, None)
        staff_obj = getattr(role_obj, "staff", None)
        if getattr(staff_obj, "pk", None):
            staff_q |= Q(recipient_staff=staff_obj)

    query = Q(recipient_user_id=user_id)
    if parent is not None:
        query |= Q(recipient_parent=parent)
    if staff_q:
        query |= staff_q

    return ParentNotification.objects.filter(query).order_by("-created_at", "-id")



def notification_unread_count_for_parent(parent: Optional[ParentUser]) -> int:
    if not parent:
        return 0
    return parent_notifications_qs(parent, unread_only=True).count()


# ============================================================
# PRIVATE CHAT CANDIDATES
# ============================================================


def available_parents_for_private_chat(parent: Optional[ParentUser], student: Optional[Student] = None):
    if not parent:
        return ParentUser.objects.none()

    qs = ParentUser.objects.exclude(pk=parent.pk)

    if student is not None:
        classmate_ids = list(classmates_for_student(student, include_self=False).values_list("id", flat=True))
        if classmate_ids:
            matched_parent_ids: set[int] = set()
            for mate in Student.objects.filter(pk__in=classmate_ids):
                for field_name in ("parent", "parentuser", "parent_user"):
                    parent_obj = getattr(mate, field_name, None)
                    if isinstance(parent_obj, ParentUser):
                        matched_parent_ids.add(parent_obj.pk)
                for field_name in ("parents", "parent_users"):
                    rel = getattr(mate, field_name, None)
                    if rel is not None and hasattr(rel, "values_list"):
                        try:
                            matched_parent_ids.update(rel.values_list("id", flat=True))
                        except Exception:
                            pass
            if matched_parent_ids:
                qs = qs.filter(pk__in=sorted(matched_parent_ids))
            else:
                qs = qs.none()

    return qs.order_by("id")


# ============================================================
# UNREAD / NAV COUNT HELPERS
# ============================================================


def academic_unread_count_for_parent(parent: Optional[ParentUser]) -> int:
    if not parent:
        return 0

    student_ids = list(get_parent_students(parent).values_list("id", flat=True))
    if not student_ids:
        return 0

    try:
        from academic.models import AcademicAnswer  # imported lazily to avoid circular import

        return AcademicAnswer.objects.filter(
            student_id__in=student_ids,
            mark_comment=False,
        ).count()
    except Exception:
        return 0



def teacher_unread_count_for_parent(parent: Optional[ParentUser]) -> int:
    """
    IMPORTANT:
    We intentionally return 0 for now.

    Existing StudentComments rows represent parent-authored legacy comments,
    not confirmed unread teacher-to-parent replies. Counting them as unread for
    the parent causes badges to disappear only locally and reappear on refresh.

    Until there is a true incoming teacher reply/read-receipt model, this lane
    must not contribute to unread counters.
    """
    return 0



def message_unread_count_for_parent(parent: Optional[ParentUser]) -> int:
    if not parent:
        return 0
    return academic_unread_count_for_parent(parent) + teacher_unread_count_for_parent(parent) + chat_unread_count_for_parent(parent)



def portal_unread_count_for_parent(parent: Optional[ParentUser]) -> int:
    if not parent:
        return 0
    return (
        notification_unread_count_for_parent(parent)
        + challenge_unread_notification_count_for_parent(parent)
        + forum_unread_count_for_parent(parent)
        + announcement_unread_count_for_parent(parent)
    )


# ============================================================
# DASHBOARD COUNTS
# ============================================================


def compute_parent_nav_counts(parent: Optional[ParentUser]) -> dict:
    if not parent:
        return {
            "messages": 0,
            "teacher_unread": 0,
            "challenges": 0,
            "forums": 0,
            "announcements": 0,
            "chat_unread": 0,
            "academic_unread": 0,
            "challenge_unread": 0,
            "challenge_open": 0,
            "forum_unread": 0,
            "announcement_unread": 0,
            "notification_unread": 0,
            "portal_unread": 0,
            "total": 0,
        }

    academic_unread = academic_unread_count_for_parent(parent)
    teacher_unread = teacher_unread_count_for_parent(parent)
    chat_unread = chat_unread_count_for_parent(parent)
    challenge_unread = challenge_unread_notification_count_for_parent(parent)
    forum_unread = forum_unread_count_for_parent(parent)
    announcement_unread = announcement_unread_count_for_parent(parent)
    notification_unread = notification_unread_count_for_parent(parent)

    challenge_open = parent_challenges_qs(parent).exclude(
        status__in=[
            ParentChallengeCase.Status.RESOLVED,
            ParentChallengeCase.Status.CLOSED,
            ParentChallengeCase.Status.DISMISSED,
        ]
    ).count()

    challenge_count = parent_challenges_qs(parent).count()
    forums_count = parent_visible_forums_qs(parent).count()
    announcements_count = parent_announcement_recipients_qs(parent).count()

    message_count = academic_unread + teacher_unread + chat_unread
    portal_unread = notification_unread + challenge_unread + forum_unread + announcement_unread
    total_unread = message_count + portal_unread

    return {
        "messages": _int(message_count),
        "teacher_unread": _int(teacher_unread),
        "challenges": _int(challenge_count),
        "forums": _int(forums_count),
        "announcements": _int(announcements_count),
        "chat_unread": _int(chat_unread),
        "academic_unread": _int(academic_unread),
        "challenge_unread": _int(challenge_unread),
        "challenge_open": _int(challenge_open),
        "forum_unread": _int(forum_unread),
        "announcement_unread": _int(announcement_unread),
        "notification_unread": _int(notification_unread),
        "portal_unread": _int(portal_unread),
        "total": _int(total_unread),
    }


# ============================================================
# ALIASES / CONVENIENCE ACCESSORS
# ============================================================


def notification_count_for_parent(parent: Optional[ParentUser]) -> int:
    return notification_unread_count_for_parent(parent)



def message_count_for_parent(parent: Optional[ParentUser]) -> int:
    return message_unread_count_for_parent(parent)
