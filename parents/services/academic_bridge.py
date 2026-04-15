from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from accounts.models import ParentUser
from apps.staffs.models import Staff
from apps.students.models import Student

try:
    from apps.staffs.models import ClassTeacherAssignment
except Exception:  # pragma: no cover
    ClassTeacherAssignment = None  # type: ignore

try:
    from apps.result.models import TeachingAssignment
except Exception:  # pragma: no cover
    TeachingAssignment = None  # type: ignore

from academic.models import (
    AcademicParentAnnouncement,
    AcademicParentChallengeRoute,
    AcademicParentCommunicationRule,
    AcademicParentForum,
)

from ..models import (
    ParentAnnouncement,
    ParentAnnouncementRecipient,
    ParentChallengeCase,
    ParentChatParticipant,
    ParentChatRoom,
    ParentForum,
    ParentNotification,
)

try:
    from .chat_service import ensure_participant
except Exception:  # pragma: no cover
    ensure_participant = None  # type: ignore


# ============================================================
# SMALL HELPERS
# ============================================================


def _safe_target_value(enum_cls, attr_name: str, fallback: str) -> str:
    try:
        return getattr(enum_cls, attr_name)
    except Exception:
        return fallback



def _parent_user_for_parent(parent: Optional[ParentUser]):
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
        from django.contrib.auth import get_user_model

        User = get_user_model()
        return User.objects.filter(pk=parent.pk).first()
    except Exception:
        return None



def _student_parent_ids(student: Optional[Student]) -> set[int]:
    parent_ids: set[int] = set()
    if not student:
        return parent_ids

    for attr_name in ("parent", "parentuser", "parent_user"):
        value = getattr(student, attr_name, None)

        if isinstance(value, ParentUser):
            parent_ids.add(value.pk)
        elif hasattr(value, "all"):
            try:
                parent_ids.update(value.all().values_list("id", flat=True))
            except Exception:
                pass

    return parent_ids



def _parents_for_class(student_class) -> list[ParentUser]:
    if not student_class:
        return []

    parent_ids: set[int] = set()
    for student in Student.objects.filter(current_class=student_class):
        parent_ids.update(_student_parent_ids(student))

    if not parent_ids:
        return []

    return list(ParentUser.objects.filter(pk__in=parent_ids).order_by("id"))



def _parents_for_single_student(student: Optional[Student]) -> list[ParentUser]:
    if not student:
        return []

    ids = _student_parent_ids(student)
    if not ids:
        return []

    return list(ParentUser.objects.filter(pk__in=ids).order_by("id"))



def _specificity(obj) -> int:
    score = 0
    for field_name in (
        "student_id",
        "student_class_id",
        "subject_id",
        "session_id",
        "term_id",
        "exam_id",
        "exam_window_id",
    ):
        if getattr(obj, field_name, None):
            score += 1
    return score



def _matches_scope(
    obj,
    *,
    student=None,
    student_class=None,
    subject=None,
    session=None,
    term=None,
    exam=None,
    exam_window=None,
) -> bool:
    checks = [
        ("student_id", getattr(student, "id", None)),
        ("student_class_id", getattr(student_class, "id", None)),
        ("subject_id", getattr(subject, "id", None)),
        ("session_id", getattr(session, "id", None)),
        ("term_id", getattr(term, "id", None)),
        ("exam_id", getattr(exam, "id", None)),
        ("exam_window_id", getattr(exam_window, "id", None)),
    ]

    for field_name, expected in checks:
        configured = getattr(obj, field_name, None)
        if configured and configured != expected:
            return False

    return True


# ============================================================
# FORUM SYNC
# ============================================================


def _runtime_forum_type(academic_forum: AcademicParentForum) -> str:
    subject_value = _safe_target_value(
        AcademicParentForum.ForumType,
        "SUBJECT",
        "subject",
    )
    announcement_reply_value = _safe_target_value(
        AcademicParentForum.ForumType,
        "ANNOUNCEMENT_REPLY",
        "announcement_reply",
    )
    support_value = _safe_target_value(
        AcademicParentForum.ForumType,
        "SUPPORT",
        "support",
    )

    if academic_forum.forum_type == subject_value:
        return ParentForum.ForumType.SUBJECT
    if academic_forum.forum_type == announcement_reply_value:
        return ParentForum.ForumType.ANNOUNCEMENT_REPLY
    if academic_forum.forum_type == support_value:
        return ParentForum.ForumType.SUPPORT
    return ParentForum.ForumType.CLASS



def sync_parent_forum_from_academic(academic_forum: AcademicParentForum) -> ParentForum:
    """
    Academic forum ndiyo master.
    ParentForum ndiyo runtime object inayotumiwa na parent portal.
    """
    defaults = {
        "student_class": academic_forum.student_class,
        "subject": academic_forum.subject,
        "session": academic_forum.session,
        "term": academic_forum.term,
        "exam": academic_forum.exam,
        "exam_window": academic_forum.exam_window,
        "forum_type": _runtime_forum_type(academic_forum),
        "title": academic_forum.title,
        "description": academic_forum.description,
        "moderated_by": academic_forum.moderated_by,
        "allow_parent_topics": getattr(academic_forum, "allow_parent_topics", True),
        "allow_parent_replies": getattr(academic_forum, "allow_parent_replies", True),
        "allow_teacher_reply": getattr(academic_forum, "allow_teacher_reply", True),
        "is_active": getattr(academic_forum, "is_active", True),
        "is_archived": getattr(academic_forum, "is_archived", False),
        "is_deleted": False,
        "deleted_at": None,
    }

    forum, _created = ParentForum.objects.update_or_create(
        academic_forum=academic_forum,
        defaults=defaults,
    )
    return forum


# ============================================================
# ANNOUNCEMENT SYNC
# ============================================================


def _announcement_target_parents(
    announcement: AcademicParentAnnouncement,
) -> list[ParentUser]:
    scope = getattr(announcement, "scope_type", "")

    scope_all = _safe_target_value(
        AcademicParentAnnouncement.ScopeType,
        "ALL_PARENTS",
        "all_parents",
    )
    scope_class = _safe_target_value(
        AcademicParentAnnouncement.ScopeType,
        "CLASS",
        "class",
    )
    scope_subject_class = _safe_target_value(
        AcademicParentAnnouncement.ScopeType,
        "SUBJECT_CLASS",
        "subject_class",
    )
    scope_single_student = _safe_target_value(
        AcademicParentAnnouncement.ScopeType,
        "SINGLE_STUDENT_PARENT",
        "single_student_parent",
    )
    scope_single_parent = _safe_target_value(
        AcademicParentAnnouncement.ScopeType,
        "SINGLE_PARENT",
        "single_parent",
    )

    if scope == scope_all:
        return list(ParentUser.objects.all().order_by("id"))

    if scope == scope_class:
        return _parents_for_class(getattr(announcement, "student_class", None))

    if scope == scope_subject_class:
        # Mfumo wa parent portal kwa sasa unalenga parents wa class husika.
        return _parents_for_class(getattr(announcement, "student_class", None))

    if scope == scope_single_student:
        return _parents_for_single_student(getattr(announcement, "student", None))

    if scope == scope_single_parent and getattr(announcement, "target_parent_id", None):
        return [announcement.target_parent]

    return []



def sync_parent_announcement_from_academic(
    academic_announcement: AcademicParentAnnouncement,
) -> ParentAnnouncement:
    """
    Academic announcement husync kwenda runtime ParentAnnouncement
    na kutengeneza recipients wa parent portal.
    """
    with transaction.atomic():
        runtime_announcement, _created = ParentAnnouncement.objects.update_or_create(
            academic_announcement=academic_announcement,
            defaults={
                "scope_type": academic_announcement.scope_type,
                "title": academic_announcement.title,
                "body": academic_announcement.body,
                "attachment": academic_announcement.attachment,
                "student_class": academic_announcement.student_class,
                "subject": academic_announcement.subject,
                "student": academic_announcement.student,
                "target_parent": academic_announcement.target_parent,
                "session": academic_announcement.session,
                "term": academic_announcement.term,
                "exam": academic_announcement.exam,
                "exam_window": academic_announcement.exam_window,
                "posted_by": academic_announcement.posted_by,
                "pinned": getattr(academic_announcement, "pinned", False),
                "is_active": getattr(academic_announcement, "is_active", True),
                "publish_from": academic_announcement.publish_from,
                "publish_to": academic_announcement.publish_to,
                "is_deleted": False,
                "deleted_at": None,
            },
        )

        target_parents = _announcement_target_parents(academic_announcement)
        target_parent_ids = {parent.id for parent in target_parents}

        ParentAnnouncementRecipient.objects.filter(
            announcement=runtime_announcement
        ).exclude(parent_id__in=target_parent_ids).delete()

        now = timezone.now()

        for parent in target_parents:
            recipient, _ = ParentAnnouncementRecipient.objects.get_or_create(
                announcement=runtime_announcement,
                parent=parent,
                defaults={"delivered_at": now},
            )

            ParentNotification.objects.get_or_create(
                event_key=f"academic-announcement-{academic_announcement.id}-to-{parent.id}",
                defaults={
                    "recipient_parent": parent,
                    "recipient_user": _parent_user_for_parent(parent),
                    "category": ParentNotification.Category.ANNOUNCEMENT,
                    "title": runtime_announcement.title,
                    "body": (runtime_announcement.body or "")[:255],
                    "action_url": f"/parents/announcements/{recipient.id}/",
                    "announcement": runtime_announcement,
                    "payload": {
                        "announcement_id": runtime_announcement.id,
                        "recipient_id": recipient.id,
                        "academic_announcement_id": academic_announcement.id,
                    },
                    "pushed_at": now,
                    "delivery_state": ParentNotification.DeliveryState.SENT,
                },
            )

        return runtime_announcement


# ============================================================
# STAFF RESOLUTION
# ============================================================


def _resolve_class_teacher(
    *,
    student_class=None,
    session=None,
    term=None,
) -> Optional[Staff]:
    if ClassTeacherAssignment is None or not student_class:
        return None

    qs = ClassTeacherAssignment.objects.filter(student_class=student_class)

    if session is not None:
        try:
            qs = qs.filter(session=session)
        except Exception:
            try:
                qs = qs.filter(academic_session=session)
            except Exception:
                pass

    if term is not None:
        try:
            qs = qs.filter(term=term)
        except Exception:
            try:
                qs = qs.filter(academic_term=term)
            except Exception:
                pass

    try:
        obj = qs.select_related("staff").order_by("-id").first()
    except Exception:
        obj = qs.first()

    return getattr(obj, "staff", None) if obj else None



def _resolve_subject_teacher(
    *,
    student_class=None,
    subject=None,
    session=None,
    term=None,
) -> Optional[Staff]:
    if TeachingAssignment is None or not student_class or not subject:
        return None

    qs = TeachingAssignment.objects.all()

    for field_name, value in (
        ("student_class", student_class),
        ("subject", subject),
        ("session", session),
        ("term", term),
    ):
        try:
            if value is not None:
                qs = qs.filter(**{field_name: value})
        except Exception:
            pass

    try:
        obj = qs.select_related("staff").order_by("-id").first()
    except Exception:
        obj = qs.first()

    return getattr(obj, "staff", None) if obj else None



def _resolve_staff_for_target(
    target: str,
    *,
    assigned_staff: Optional[Staff] = None,
    student_class=None,
    subject=None,
    session=None,
    term=None,
) -> Optional[Staff]:
    if assigned_staff is not None:
        return assigned_staff

    subject_teacher_value = _safe_target_value(
        AcademicParentCommunicationRule.Target,
        "SUBJECT_TEACHER",
        "subject_teacher",
    )
    class_teacher_value = _safe_target_value(
        AcademicParentCommunicationRule.Target,
        "CLASS_TEACHER",
        "class_teacher",
    )

    if target == subject_teacher_value:
        return _resolve_subject_teacher(
            student_class=student_class,
            subject=subject,
            session=session,
            term=term,
        )

    if target == class_teacher_value:
        return _resolve_class_teacher(
            student_class=student_class,
            session=session,
            term=term,
        )

    return None


# ============================================================
# COMMUNICATION RULE RESOLUTION
# ============================================================

@dataclass
class ResolvedCommunicationRule:
    rule: Optional[AcademicParentCommunicationRule]
    target: str
    assigned_staff: Optional[Staff]



def resolve_communication_rule(
    *,
    student=None,
    student_class=None,
    subject=None,
    session=None,
    term=None,
    exam=None,
    exam_window=None,
) -> ResolvedCommunicationRule:
    default_target = ParentChatRoom.RouteTarget.ACADEMIC

    qs = AcademicParentCommunicationRule.objects.filter(
        is_active=True,
        allow_chat=True,
    ).select_related(
        "assigned_staff",
        "student",
        "student_class",
        "subject",
        "session",
        "term",
        "exam",
        "exam_window",
    )

    matched = [
        item
        for item in qs
        if _matches_scope(
            item,
            student=student,
            student_class=student_class,
            subject=subject,
            session=session,
            term=term,
            exam=exam,
            exam_window=exam_window,
        )
    ]

    if not matched:
        return ResolvedCommunicationRule(rule=None, target=default_target, assigned_staff=None)

    matched.sort(key=lambda item: (item.priority, -_specificity(item), item.id))
    selected = matched[0]

    assigned_staff = _resolve_staff_for_target(
        selected.target,
        assigned_staff=selected.assigned_staff,
        student_class=student_class,
        subject=subject,
        session=session,
        term=term,
    )

    return ResolvedCommunicationRule(
        rule=selected,
        target=selected.target,
        assigned_staff=assigned_staff,
    )



def apply_communication_rule_to_room(room: ParentChatRoom) -> ParentChatRoom:
    student = room.student
    student_class = room.student_class or getattr(student, "current_class", None)
    subject = room.subject
    exam_window = room.exam_window
    session = room.session or getattr(exam_window, "session", None)
    term = room.term or getattr(exam_window, "term", None)
    exam = room.exam or getattr(exam_window, "exam_type", None)

    resolved = resolve_communication_rule(
        student=student,
        student_class=student_class,
        subject=subject,
        session=session,
        term=term,
        exam=exam,
        exam_window=exam_window,
    )

    room.route_target = resolved.target
    room.assigned_staff = resolved.assigned_staff
    room.metadata = {
        **(room.metadata or {}),
        "academic_rule_id": getattr(resolved.rule, "id", None),
        "academic_rule_name": getattr(resolved.rule, "name", ""),
        "route_source": "academic_communication_rule" if resolved.rule else "default_academic_route",
    }
    room.save()

    if resolved.assigned_staff and ensure_participant is not None:
        ensure_participant(
            room=room,
            staff=resolved.assigned_staff,
            role=room.route_target,
            can_send=True,
            can_upload=True,
        )

    return room


# ============================================================
# CHALLENGE ROUTE RESOLUTION
# ============================================================

@dataclass
class ResolvedChallengeRoute:
    route: Optional[AcademicParentChallengeRoute]
    target: str
    assigned_staff: Optional[Staff]



def resolve_challenge_route(
    *,
    challenge_type: str,
    student=None,
    student_class=None,
    subject=None,
    session=None,
    term=None,
    exam=None,
    exam_window=None,
) -> ResolvedChallengeRoute:
    default_target = ParentChatRoom.RouteTarget.ACADEMIC

    qs = AcademicParentChallengeRoute.objects.filter(
        is_active=True,
        challenge_type=challenge_type,
    ).select_related(
        "assigned_staff",
        "student",
        "student_class",
        "subject",
        "session",
        "term",
        "exam",
        "exam_window",
    )

    matched = [
        item
        for item in qs
        if _matches_scope(
            item,
            student=student,
            student_class=student_class,
            subject=subject,
            session=session,
            term=term,
            exam=exam,
            exam_window=exam_window,
        )
    ]

    if not matched:
        return ResolvedChallengeRoute(route=None, target=default_target, assigned_staff=None)

    matched.sort(key=lambda item: (item.priority, -_specificity(item), item.id))
    selected = matched[0]

    assigned_staff = _resolve_staff_for_target(
        selected.target,
        assigned_staff=selected.assigned_staff,
        student_class=student_class,
        subject=subject,
        session=session,
        term=term,
    )

    return ResolvedChallengeRoute(
        route=selected,
        target=selected.target,
        assigned_staff=assigned_staff,
    )



def _build_or_update_challenge_room(
    *,
    case: ParentChallengeCase,
    resolved: ResolvedChallengeRoute,
) -> ParentChatRoom:
    room = case.chat_room

    if room is None:
        room = ParentChatRoom(
            title=case.title,
            room_type=ParentChatRoom.RoomType.CHALLENGE,
            parent_owner=case.parent,
            source_app="parents",
            source_model="ParentChallengeCase",
            source_pk=case.pk,
            is_private=True,
        )

    room.title = case.title
    room.room_type = ParentChatRoom.RoomType.CHALLENGE
    room.route_target = resolved.target
    room.parent_owner = case.parent
    room.student = case.student
    room.student_class = case.student_class
    room.subject = case.subject
    room.exam_window = case.exam_window
    room.session = case.session
    room.term = case.term
    room.exam = case.exam
    room.assigned_staff = resolved.assigned_staff
    room.source_app = "parents"
    room.source_model = "ParentChallengeCase"
    room.source_pk = case.pk
    room.is_private = True
    room.status = ParentChatRoom.Status.ACTIVE
    room.metadata = {
        **(room.metadata or {}),
        "challenge_case_id": case.pk,
        "challenge_type": case.challenge_type,
        "academic_route_id": getattr(resolved.route, "id", None),
        "academic_route_target": resolved.target,
    }
    room.save()
    return room



def apply_challenge_route(
    case: ParentChallengeCase,
    *,
    create_chat_room: bool = True,
) -> ParentChallengeCase:
    resolved = resolve_challenge_route(
        challenge_type=case.challenge_type,
        student=case.student,
        student_class=case.student_class,
        subject=case.subject,
        session=case.session,
        term=case.term,
        exam=case.exam,
        exam_window=case.exam_window,
    )

    with transaction.atomic():
        updates = []

        if case.assigned_staff_id != getattr(resolved.assigned_staff, "id", None):
            case.assigned_staff = resolved.assigned_staff
            updates.append("assigned_staff")

        if case.status == ParentChallengeCase.Status.OPEN:
            case.status = ParentChallengeCase.Status.UNDER_REVIEW
            updates.append("status")

        case.metadata = {
            **(case.metadata or {}),
            "academic_route_id": getattr(resolved.route, "id", None),
            "academic_route_target": resolved.target,
        }
        updates.append("metadata")

        if create_chat_room:
            room = _build_or_update_challenge_room(case=case, resolved=resolved)
            if case.chat_room_id != room.id:
                case.chat_room = room
                updates.append("chat_room")

        if updates:
            updates.append("updated_at")
            case.save(update_fields=list(dict.fromkeys(updates)))

        if create_chat_room and case.chat_room_id and ensure_participant is not None:
            parent_user = _parent_user_for_parent(case.parent)
            ensure_participant(
                room=case.chat_room,
                user=parent_user,
                parent=case.parent,
                role=ParentChatParticipant.Role.PARENT,
                can_send=True,
                can_upload=True,
            )

            if case.assigned_staff:
                ensure_participant(
                    room=case.chat_room,
                    staff=case.assigned_staff,
                    role=resolved.target,
                    can_send=True,
                    can_upload=True,
                )

        return case
