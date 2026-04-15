from __future__ import annotations

from decimal import Decimal as D
from typing import Any, Optional
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q, QuerySet
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from accounts.models import ParentUser
from apps.result.models import ExamWindow, ResultAggregate, ResultSubjectAggregate
from apps.students.models import Student, StudentTermAssignment

try:
    from apps.corecode.models import AcademicSession
except Exception:  # pragma: no cover
    AcademicSession = None  # type: ignore

try:
    from apps.finance.models import Invoice
except Exception:  # pragma: no cover
    Invoice = None  # type: ignore

try:
    from academic.models import AcademicAnswer
except Exception:  # pragma: no cover
    AcademicAnswer = None  # type: ignore

try:
    from apps.result.models import WindowStatus
except Exception:  # pragma: no cover
    WindowStatus = None  # type: ignore

from .forms import (
    ParentChallengeCaseForm,
    ParentChatMarkReadForm,
    ParentChatMessageSendForm,
    ParentCommentsForm,
    ParentForumReactionForm,
    ParentForumReplyForm,
    ParentForumReportForm,
    ParentForumTopicForm,
    ParentParentPrivateChatOpenForm,
    ParentSchoolChatRoomOpenForm,
    StudentCommentsForm,
)
from .models import (
    ParentChallengeCase,
    ParentChatMessage,
    ParentChatParticipant,
    ParentChatRoom,
    ParentForumReply,
    ParentNotification,
    StudentComments,
)
from .utils import (
    available_parents_for_private_chat,
    classmates_for_student,
    compute_parent_nav_counts,
    get_first_parent_student,
    get_parent_participant_for_room,
    get_parent_profile,
    get_parent_students,
    parent_announcement_recipients_qs,
    parent_chat_messages_qs,
    parent_chat_rooms_qs,
    parent_challenges_qs,
    parent_forum_replies_qs,
    parent_notifications_qs,
    parent_visible_forum_topics_qs,
    parent_visible_forums_qs,
    room_display_title,
    room_unread_count_for_participant,
    safe_reverse,
    student_display_name,
    student_subjects,
    subject_teachers_for_student,
)


# ============================================================
# SMALL GENERIC HELPERS
# ============================================================


def _is_ajax(request: HttpRequest) -> bool:
    return request.headers.get("x-requested-with") == "XMLHttpRequest"



def _trim(value) -> str:
    return (value or "").strip()



def _append_query(url: str, **params) -> str:
    if not url:
        return ""
    clean = {k: v for k, v in params.items() if v not in (None, "", [], (), {})}
    if not clean:
        return url
    return f"{url}?{urlencode(clean)}"



def _paginate(request: HttpRequest, qs_or_list, per_page: int = 10):
    paginator = Paginator(qs_or_list, per_page)
    return paginator.get_page(request.GET.get("page"))



def _safe_name(value, default: str = "—") -> str:
    if value is None:
        return default

    for attr in ("name", "username", "title"):
        text = getattr(value, attr, None)
        if text:
            return str(text).strip()

    first = getattr(value, "firstname", "") or getattr(value, "first_name", "")
    middle = getattr(value, "middle_name", "")
    last = getattr(value, "surname", "") or getattr(value, "last_name", "")
    full = " ".join([x for x in [first, middle, last] if x]).strip()
    return full or str(value).strip() or default



def _student_initial(student: Optional[Student]) -> str:
    if not student:
        return "M"
    name = student_display_name(student)
    return name[:1].upper() if name else "M"



def _safe_file_url(field_file) -> str:
    try:
        if field_file and getattr(field_file, "name", ""):
            return field_file.url
    except Exception:
        pass
    return ""



def _to_int(value) -> int:
    try:
        return int(value or 0)
    except Exception:
        return 0



def _setting_path(name: str, default: str = "", *, allow_blank: bool = False) -> str:
    value = getattr(settings, name, default)
    if value is None:
        return "" if allow_blank else default
    value = str(value).strip()
    if not value:
        return "" if allow_blank else default
    return value



def _json_ok(**payload):
    data = {"ok": True}
    data.update(payload)
    return JsonResponse(data)



def _json_error(message: str, *, status: int = 400, errors=None, **payload):
    data = {"ok": False, "message": message}
    if errors is not None:
        data["errors"] = errors
    data.update(payload)
    return JsonResponse(data, status=status)


# ============================================================
# PARENT / STUDENT RESOLUTION
# ============================================================


def _parent_or_403(request: HttpRequest):
    parent = get_parent_profile(request.user)
    if not parent:
        raise PermissionDenied("Parent access only.")
    return parent



def _parent_students(parent) -> QuerySet[Student]:
    try:
        return get_parent_students(parent).select_related("current_class").distinct()
    except Exception:
        return Student.objects.none()



def parent_owns_student(parent, student: Student) -> bool:
    if not parent or not student:
        return False
    return _parent_students(parent).filter(pk=student.pk).exists()



def _owned_student_or_404(request: HttpRequest, student_id: int) -> Student:
    parent = _parent_or_403(request)
    student = get_object_or_404(Student.objects.select_related("current_class"), pk=student_id)
    if not parent_owns_student(parent, student):
        raise PermissionDenied("Unaweza kuona taarifa za mtoto wako tu.")
    return student


# ============================================================
# RESULT HELPERS
# ============================================================


def _published_aggregates_for_student(student: Student):
    qs = ResultAggregate.objects.filter(student=student).select_related(
        "window",
        "window__session",
        "window__term",
        "window__exam_type",
        "student",
        "student__current_class",
    )

    if WindowStatus is not None:
        try:
            qs = qs.filter(window__status=WindowStatus.PUBLISHED)
        except Exception:
            qs = qs.filter(window__status="published")
    else:
        try:
            qs = qs.filter(window__status="published")
        except Exception:
            pass

    return qs.order_by("-window_id", "-id")



def latest_published_aggregate_for_student(student: Student):
    return _published_aggregates_for_student(student).first()



def resolve_published_window_for_student(student: Student, raw_window_id: Any) -> Optional[ExamWindow]:
    raw = str(raw_window_id or "").strip()
    if not raw.isdigit():
        return None

    window = ExamWindow.objects.filter(pk=int(raw)).first()
    if not window:
        return None

    exists = _published_aggregates_for_student(student).filter(window=window).exists()
    return window if exists else None



def _aggregate_average(aggregate):
    if aggregate is None:
        return None
    for name in ("overall_average", "average", "avg"):
        value = getattr(aggregate, name, None)
        if value not in (None, ""):
            return value
    return None



def _aggregate_letter(aggregate):
    if aggregate is None:
        return ""
    for name in ("final_letter", "letter", "grade"):
        value = getattr(aggregate, name, None)
        if value not in (None, ""):
            return value
    return ""



def _aggregate_position(aggregate):
    if aggregate is None:
        return None
    for name in ("position_in_class", "position", "rank"):
        value = getattr(aggregate, name, None)
        if value not in (None, ""):
            return value
    return None



def _window_class_total_for_student(student: Student, aggregate=None):
    if aggregate is not None:
        for name in (
            "class_size",
            "class_count",
            "student_count",
            "total_students",
            "total_students_in_class",
        ):
            value = getattr(aggregate, name, None)
            if value not in (None, "", 0):
                return value

    student_class = getattr(student, "current_class", None)
    if not student_class:
        return None

    if aggregate is not None:
        try:
            count = ResultAggregate.objects.filter(
                window=aggregate.window,
                student__current_class=student_class,
            ).count()
            if count:
                return count
        except Exception:
            pass

    try:
        count = Student.objects.filter(current_class=student_class).count()
        return count or None
    except Exception:
        return None



def _position_summary(position, total_students):
    if position in (None, "", 0):
        return ""
    if total_students in (None, "", 0):
        return f"Amekuwa wa {position}."
    return f"Amekuwa wa {position} kati ya wanafunzi {total_students}."



def _result_status_label(letter: str) -> str:
    return {
        "A": "Vizuri sana",
        "B": "Vizuri",
        "C": "Wastani mzuri",
        "D": "Wastani",
        "E": "Inahitaji juhudi zaidi",
        "F": "Haijafaulu",
    }.get((letter or "").upper(), "—")



def _recent_rows_for_student(student: Student, limit: int = 3) -> list[dict]:
    rows: list[dict] = []
    for agg in _published_aggregates_for_student(student)[:limit]:
        window = agg.window
        rows.append(
            {
                "student": student,
                "student_name": student_display_name(student),
                "window_id": window.id,
                "window_name": getattr(window, "name", "") or _safe_name(getattr(window, "exam_type", None)),
                "session_name": _safe_name(getattr(window, "session", None)),
                "term_name": _safe_name(getattr(window, "term", None)),
                "exam_name": _safe_name(getattr(window, "exam_type", None)),
                "average": _aggregate_average(agg),
                "letter": _aggregate_letter(agg),
                "detail_url": reverse("parents:result-detail", args=[student.id, window.id]),
            }
        )
    return rows


# ============================================================
# LEGACY ACADEMIC / TEACHER MESSAGE HELPERS
# ============================================================


def _window_from_request_for_student(student: Student, request: HttpRequest) -> Optional[ExamWindow]:
    raw = (
        request.POST.get("window_id")
        or request.GET.get("window")
        or request.POST.get("window")
        or ""
    )
    return resolve_published_window_for_student(student, raw)



def _model_has_field(model_or_instance, field_name: str) -> bool:
    try:
        model_or_instance._meta.get_field(field_name)
        return True
    except Exception:
        return False



def _academic_answers_qs(student: Student, selected_window: Optional[ExamWindow] = None):
    if AcademicAnswer is None:
        return []

    qs = AcademicAnswer.objects.filter(student=student)

    for rel in ("session", "term", "exam"):
        try:
            if _model_has_field(AcademicAnswer, rel):
                qs = qs.select_related(rel)
        except Exception:
            pass

    if selected_window:
        filters = {}
        if _model_has_field(AcademicAnswer, "session"):
            filters["session"] = selected_window.session
        if _model_has_field(AcademicAnswer, "term"):
            filters["term"] = selected_window.term
        if _model_has_field(AcademicAnswer, "exam"):
            filters["exam"] = selected_window.exam_type
        if filters:
            qs = qs.filter(**filters)

    if _model_has_field(AcademicAnswer, "date_commented"):
        return qs.order_by("date_commented", "id")
    if _model_has_field(AcademicAnswer, "created_at"):
        return qs.order_by("created_at", "id")
    return qs.order_by("id")



def _unread_count_by_possible_fields(qs, model, fallback_field: Optional[str] = None) -> int:
    for field_name in ("is_read_by_parent", "read_by_parent", "parent_read", "is_parent_read"):
        if _model_has_field(model, field_name):
            return qs.filter(Q(**{field_name: False}) | Q(**{field_name: None})).count()

    if fallback_field and _model_has_field(model, fallback_field):
        try:
            return qs.filter(**{fallback_field: False}).count()
        except Exception:
            return 0
    return 0



def _academic_unread_count_for_student(student: Student, selected_window: Optional[ExamWindow] = None) -> int:
    if AcademicAnswer is None:
        return 0

    qs = AcademicAnswer.objects.filter(student=student)
    if selected_window:
        filters = {}
        if _model_has_field(AcademicAnswer, "session"):
            filters["session"] = selected_window.session
        if _model_has_field(AcademicAnswer, "term"):
            filters["term"] = selected_window.term
        if _model_has_field(AcademicAnswer, "exam"):
            filters["exam"] = selected_window.exam_type
        if filters:
            qs = qs.filter(**filters)

    return _unread_count_by_possible_fields(qs, AcademicAnswer, fallback_field="mark_comment")



def _teacher_unread_count_for_student(parent, student: Student) -> int:
    """
    StudentComments ni parent-authored legacy rows.
    Haya hayapaswi kuhesabiwa kama unread ya parent.
    """
    return 0



def _style_parent_message_forms(academic_form, teacher_form):
    for form, placeholder in (
        (academic_form, "Andika ujumbe wako kwenda Academic..."),
        (teacher_form, "Andika ujumbe wako kwenda Class Teacher..."),
    ):
        try:
            form.fields["comment"].widget.attrs.update(
                {"placeholder": placeholder, "autocomplete": "off"}
            )
        except Exception:
            pass
        try:
            form.fields["audio_comment"].widget.attrs.update({"accept": "audio/*"})
        except Exception:
            pass


# ============================================================
# CHAT HELPERS
# ============================================================


def _relevant_rooms_for_student(parent, student: Student):
    try:
        return parent_chat_rooms_qs(parent, student=student).order_by("-last_message_at", "-id")
    except Exception:
        current_class = getattr(student, "current_class", None)
        return parent_chat_rooms_qs(parent).filter(
            Q(student=student) | Q(student__isnull=True, student_class=current_class)
        ).order_by("-last_message_at", "-id")



def _school_rooms_for_student(parent, student: Student):
    return _relevant_rooms_for_student(parent, student).filter(
        room_type__in=[
            ParentChatRoom.RoomType.PARENT_SCHOOL_PRIVATE,
            ParentChatRoom.RoomType.CHALLENGE,
            ParentChatRoom.RoomType.SUPPORT,
        ]
    )



def _parent_rooms_for_student(parent, student: Student):
    return _relevant_rooms_for_student(parent, student).filter(
        room_type=ParentChatRoom.RoomType.PARENT_PARENT_PRIVATE
    )



def _find_parent_parent_room(parent_a, parent_b, student: Optional[Student] = None):
    qs = (
        ParentChatRoom.objects.filter(
            room_type=ParentChatRoom.RoomType.PARENT_PARENT_PRIVATE,
            is_deleted=False,
            participants__parent=parent_a,
        )
        .filter(participants__parent=parent_b)
        .distinct()
    )

    if student is not None:
        exact = qs.filter(student=student).order_by("-last_message_at", "-id").first()
        if exact:
            return exact
        null_scoped = qs.filter(student__isnull=True).order_by("-last_message_at", "-id").first()
        if null_scoped:
            return null_scoped
        return None

    return qs.order_by("-last_message_at", "-id").first()



def _resolve_room_participant(room, parent, user):
    try:
        participant = get_parent_participant_for_room(room, parent=parent, user=user)
        if participant:
            return participant
    except TypeError:
        participant = get_parent_participant_for_room(room, parent)
        if participant:
            return participant
    except Exception:
        pass

    q = Q(parent=parent) | Q(user=user)
    return (
        room.participants.select_related("parent", "user", "staff")
        .filter(q)
        .order_by("id")
        .first()
    )



def _room_or_404_for_parent(request: HttpRequest, room_id: int):
    parent = _parent_or_403(request)
    room = get_object_or_404(
        ParentChatRoom.objects.select_related(
            "student",
            "student_class",
            "subject",
            "parent_owner",
            "assigned_staff",
        ).prefetch_related("participants"),
        pk=room_id,
        is_deleted=False,
    )

    participant = _resolve_room_participant(room, parent, request.user)
    if not participant:
        raise PermissionDenied("Huna ruhusa ya kuona room hii.")

    student = getattr(room, "student", None)
    room_type = getattr(room, "room_type", None)
    student_locked_types = {
        ParentChatRoom.RoomType.PARENT_SCHOOL_PRIVATE,
        ParentChatRoom.RoomType.CHALLENGE,
        ParentChatRoom.RoomType.SUPPORT,
        ParentChatRoom.RoomType.CLASS_GROUP,
        ParentChatRoom.RoomType.SUBJECT_GROUP,
        ParentChatRoom.RoomType.ANNOUNCEMENT_REPLY,
    }

    if student and room_type in student_locked_types and not parent_owns_student(parent, student):
        raise PermissionDenied("Huna ruhusa ya kuona room hii.")

    return room, participant, student



def _sum_room_unread_counts(room_cards) -> int:
    return sum(_to_int(item.get("unread_count")) for item in room_cards)



def _room_card(room, participant, parent) -> dict:
    last_message = getattr(room, "last_message", None)
    return {
        "room": room,
        "title": room_display_title(room, parent),
        "participant": participant,
        "unread_count": _to_int(room_unread_count_for_participant(participant) if participant else 0),
        "detail_url": reverse("parents:chat-room-detail", args=[room.id]),
        "room_type": room.get_room_type_display(),
        "route_target": getattr(room, "route_target", ""),
        "last_message_at": room.last_message_at,
        "last_message_preview": getattr(room, "last_message_text", "")
        or getattr(last_message, "body", "")
        or "",
    }



def _mark_room_notifications_as_read(room, parent):
    now = timezone.now()
    parent_notifications_qs(parent, unread_only=True).filter(
        room=room,
        category=ParentNotification.Category.NEW_MESSAGE,
    ).update(
        is_read=True,
        read_at=now,
        cleared_from_counter_at=now,
        delivery_state=ParentNotification.DeliveryState.READ,
    )


# ============================================================
# FORUM HELPERS
# ============================================================


def _forum_allows_parent_topics(forum) -> bool:
    return bool(
        forum
        and getattr(forum, "is_active", False)
        and not getattr(forum, "is_archived", False)
        and getattr(forum, "allow_parent_topics", True)
    )



def _forum_allows_parent_replies(forum) -> bool:
    return bool(
        forum
        and getattr(forum, "is_active", False)
        and not getattr(forum, "is_archived", False)
        and getattr(forum, "allow_parent_replies", True)
    )



def _forum_display_title(forum) -> str:
    if not forum:
        return "Forum"

    title = _trim(getattr(forum, "title", ""))
    if title:
        return title

    parts = []
    student_class = getattr(forum, "student_class", None)
    subject = getattr(forum, "subject", None)

    if student_class:
        parts.append(_safe_name(student_class))
    if subject:
        parts.append(_safe_name(subject))

    return " • ".join(parts) if parts else "Forum ya Wazazi"



def _forum_display_subtitle(forum) -> str:
    if not forum:
        return "Forum ya wazazi."

    bits = []
    if getattr(forum, "student_class", None):
        bits.append(f"Class: {_safe_name(forum.student_class)}")
    if getattr(forum, "subject", None):
        bits.append(f"Subject: {_safe_name(forum.subject)}")
    if getattr(forum, "session", None):
        bits.append(f"Session: {_safe_name(forum.session)}")
    if getattr(forum, "term", None):
        bits.append(f"Term: {_safe_name(forum.term)}")
    if getattr(forum, "exam_window", None):
        bits.append(f"Window: {_safe_name(forum.exam_window)}")

    return " • ".join(bits) if bits else "Forum ya wazazi kwa mjadala na ushirikiano."



def _safe_topic_title(topic) -> str:
    title = _trim(getattr(topic, "title", ""))
    if title:
        return title

    body = _trim(getattr(topic, "body", ""))
    if body:
        return body[:80] + ("..." if len(body) > 80 else "")

    return f"Topic #{getattr(topic, 'pk', '—')}"



def _safe_topic_body(topic) -> str:
    return _trim(getattr(topic, "body", ""))



def _safe_topic_reply_count(topic) -> int:
    for attr in ("comments_count", "reply_count", "replies_count"):
        value = getattr(topic, attr, None)
        if value not in (None, ""):
            try:
                return int(value or 0)
            except Exception:
                pass

    try:
        replies_rel = getattr(topic, "replies", None)
        if replies_rel is not None and hasattr(replies_rel, "filter"):
            return replies_rel.filter(is_deleted=False, is_hidden=False).count()
    except Exception:
        pass

    try:
        return ParentForumReply.objects.filter(
            topic=topic,
            is_deleted=False,
            is_hidden=False,
        ).count()
    except Exception:
        return 0



def _safe_topic_last_activity(topic):
    for attr in ("last_activity_at", "updated_at", "created_at"):
        value = getattr(topic, attr, None)
        if value:
            return value
    return None



def _safe_topic_image_url(topic) -> str:
    image = getattr(topic, "image", None)
    try:
        if image and getattr(image, "name", ""):
            return image.url
    except Exception:
        pass
    return ""



def _safe_topic_detail_url(topic) -> str:
    topic_id = getattr(topic, "id", None)
    if not topic_id:
        return ""
    try:
        return reverse("parents:forum-topic-detail", args=[topic_id])
    except Exception:
        return ""



def _safe_forum_topic_search_qs(qs, q: str):
    q = _trim(q)
    if not q:
        return qs

    filters = Q(body__icontains=q) | Q(title__icontains=q)
    try:
        filters |= Q(forum__student_class__name__icontains=q)
    except Exception:
        pass
    try:
        filters |= Q(forum__subject__name__icontains=q)
    except Exception:
        pass

    try:
        return qs.filter(filters)
    except Exception:
        return qs



def _forum_card(forum) -> dict:
    try:
        topic_count = forum.topics.filter(is_deleted=False).count()
    except Exception:
        topic_count = 0

    return {
        "id": getattr(forum, "id", None),
        "forum": forum,
        "title": _forum_display_title(forum),
        "subtitle": _forum_display_subtitle(forum),
        "kind": "subject" if getattr(forum, "subject", None) else "class",
        "topic_count": int(topic_count or 0),
        "student_class_name": _safe_name(getattr(forum, "student_class", None), ""),
        "subject_name": _safe_name(getattr(forum, "subject", None), ""),
    }



def _topic_card(topic) -> dict:
    return {
        "id": getattr(topic, "id", None),
        "topic": topic,
        "forum_id": getattr(topic, "forum_id", None),
        "title": _safe_topic_title(topic),
        "body": _safe_topic_body(topic),
        "reply_count": _safe_topic_reply_count(topic),
        "last_activity_at": _safe_topic_last_activity(topic),
        "is_pinned": bool(getattr(topic, "is_pinned", False)),
        "image_url": _safe_topic_image_url(topic),
        "detail_url": _safe_topic_detail_url(topic),
        "author_name": _safe_name(
            getattr(topic, "created_by_parent", None) or getattr(topic, "created_by", None),
            "Mzazi",
        ),
        "forum_subject_name": _safe_name(getattr(getattr(topic, "forum", None), "subject", None), ""),
        "forum_class_name": _safe_name(getattr(getattr(topic, "forum", None), "student_class", None), ""),
    }


# ============================================================
# NAV CONTEXT
# ============================================================


def _set_nav_context(request: HttpRequest, parent, current_student: Optional[Student] = None, *, active_tab: str = "home") -> dict:
    children = list(_parent_students(parent))
    first_child = current_student or (children[0] if children else None)

    counts = getattr(request, "_parent_nav_counts", None)
    if counts is None:
        counts = compute_parent_nav_counts(parent) or {}

    chat_unread = _to_int(counts.get("chat_unread", 0))
    academic_unread = _to_int(counts.get("academic_unread", 0))
    teacher_unread = _to_int(counts.get("teacher_unread", 0))
    challenge_unread = _to_int(counts.get("challenge_unread", 0))
    challenge_open = _to_int(counts.get("challenge_open", 0))
    forum_unread = _to_int(counts.get("forum_unread", 0))
    announcement_unread = _to_int(counts.get("announcement_unread", 0))
    notification_unread = _to_int(counts.get("notification_unread", 0))

    message_count = _to_int(counts.get("messages", academic_unread + teacher_unread + chat_unread))
    portal_unread = _to_int(
        counts.get("portal_unread", notification_unread + challenge_unread + forum_unread + announcement_unread)
    )
    total_unread = _to_int(
        counts.get("total", message_count + challenge_unread + forum_unread + announcement_unread + notification_unread)
    )

    request._parent_nav_counts = counts
    request._parent_notification_count = portal_unread
    request._parent_first_student = first_child
    request._parent_current_student = first_child
    request._parent_active_tab = active_tab

    dashboard_url = safe_reverse("parents:dashboard") or "/"
    student_nav_url = (
        safe_reverse("parents:student-detail", student_id=first_child.id)
        if first_child else dashboard_url
    )
    messages_nav_url = (
        safe_reverse("parents:messages", student_id=first_child.id)
        if first_child else dashboard_url
    )
    chat_nav_url = (
        safe_reverse("parents:chat-home", student_id=first_child.id)
        if first_child else dashboard_url
    )
    challenge_nav_url = (
        safe_reverse("parents:challenge-home", student_id=first_child.id)
        if first_child else dashboard_url
    )
    forum_nav_url = safe_reverse("parents:forum-index") or dashboard_url
    announcement_nav_url = safe_reverse("parents:announcement-index") or dashboard_url
    notification_nav_url = safe_reverse("parents:notification-index") or dashboard_url

    nav_challenge_count = _to_int(counts.get("challenges", challenge_open or challenge_unread))
    nav_forum_count = _to_int(counts.get("forums", forum_unread))
    nav_announcement_count = _to_int(counts.get("announcements", announcement_unread))

    return {
        "parent": parent,
        "parent_profile": parent,
        "parent_children": children,
        "parent_children_count": len(children),
        "current_student": first_child,
        "current_student_name": student_display_name(first_child) if first_child else "",
        "current_student_initial": _student_initial(first_child),
        "nav_message_count": message_count,
        "nav_challenge_count": nav_challenge_count,
        "nav_forum_count": nav_forum_count,
        "nav_announcement_count": nav_announcement_count,
        "notification_count": portal_unread,
        "unread_notifications": portal_unread,
        "raw_notification_unread": notification_unread,
        "nav_portal_unread": portal_unread,
        "nav_chat_unread": chat_unread,
        "nav_thread_unread": chat_unread,
        "nav_academic_unread": academic_unread,
        "nav_teacher_unread": teacher_unread,
        "nav_challenge_unread": challenge_unread,
        "nav_challenge_open": challenge_open,
        "nav_forum_unread": forum_unread,
        "nav_announcement_unread": announcement_unread,
        "nav_total_unread": total_unread,
        "parent_nav_counts": counts,
        "student_nav_url": student_nav_url,
        "messages_nav_url": messages_nav_url,
        "thread_nav_url": chat_nav_url,
        "chat_nav_url": chat_nav_url,
        "challenge_nav_url": challenge_nav_url,
        "forum_nav_url": forum_nav_url,
        "announcement_nav_url": announcement_nav_url,
        "notification_nav_url": notification_nav_url,
        "parent_home_url": dashboard_url,
        "parent_forum_url": forum_nav_url,
        "parent_announcement_index_url": announcement_nav_url,
        "parent_notification_index_url": notification_nav_url,
        "logout_url": safe_reverse("logout") or safe_reverse("accounts:logout") or "/accounts/logout/",
        "parent_notification_ws_url": _setting_path("PARENTS_NOTIFICATION_WS_URL", "/ws/parents/notifications/", allow_blank=True),
        "parent_chat_ws_base_url": _setting_path("PARENTS_CHAT_WS_BASE_URL", "/ws/parents/chat/", allow_blank=True),
    }


# ============================================================
# SHARED RESPONSE HELPERS
# ============================================================


def _redirect_messages(student: Student, selected_window: Optional[ExamWindow] = None):
    url = reverse("parents:messages", args=[student.id])
    if selected_window:
        url = _append_query(url, window=selected_window.id)
    return redirect(url)



def _send_legacy_message_response(
    request,
    *,
    ok: bool,
    message_text: str,
    student: Student,
    selected_window: Optional[ExamWindow] = None,
    payload=None,
    errors=None,
    status=200,
):
    if _is_ajax(request):
        response = {"ok": ok, "message": message_text}
        if payload is not None:
            response.update(payload)
        if errors is not None:
            response["errors"] = errors
        return JsonResponse(response, status=status)

    if ok:
        messages.success(request, message_text)
    else:
        messages.error(request, message_text)
    return _redirect_messages(student, selected_window)


# ============================================================
# DASHBOARD
# ============================================================


@login_required
def parent_dashboard(request: HttpRequest) -> HttpResponse:
    parent = _parent_or_403(request)
    nav = _set_nav_context(request, parent, active_tab="home")

    children = list(nav["parent_children"])
    children_cards: list[dict] = []
    recent_rows: list[dict] = []

    closed_challenge_statuses = [
        ParentChallengeCase.Status.RESOLVED,
        ParentChallengeCase.Status.CLOSED,
        ParentChallengeCase.Status.DISMISSED,
    ]

    for student in children:
        latest = latest_published_aggregate_for_student(student)

        school_rooms = list(_school_rooms_for_student(parent, student)[:10])
        private_rooms = list(_parent_rooms_for_student(parent, student)[:10])

        room_cards = [
            _room_card(room, _resolve_room_participant(room, parent, request.user), parent)
            for room in (school_rooms + private_rooms)
        ]

        position_value = _aggregate_position(latest) if latest else None
        class_total_value = _window_class_total_for_student(student, aggregate=latest) if latest else None
        latest_average = _aggregate_average(latest) if latest else None
        latest_letter = _aggregate_letter(latest) if latest else ""
        latest_window = getattr(latest, "window", None) if latest else None

        open_challenges = (
            parent_challenges_qs(parent)
            .filter(student=student)
            .exclude(status__in=closed_challenge_statuses)
            .count()
        )

        child_card = {
            "student": student,
            "student_name": student_display_name(student),
            "student_initial": _student_initial(student),
            "class_name": getattr(getattr(student, "current_class", None), "name", "—"),
            "student_detail_url": reverse("parents:student-detail", args=[student.id]),
            "history_url": reverse("parents:student-history", args=[student.id]),
            "messages_url": reverse("parents:messages", args=[student.id]),
            "threads_url": safe_reverse("parents:chat-home", student_id=student.id),
            "challenges_url": safe_reverse("parents:challenge-home", student_id=student.id),
            "community_url": safe_reverse("parents:forum-index"),
            "thread_count": len(room_cards),
            "active_threads": len(room_cards),
            "thread_unread": _sum_room_unread_counts(room_cards),
            "open_challenges": open_challenges,
            "latest_result": latest,
            "latest_result_average": latest_average,
            "latest_result_letter": latest_letter,
            "latest_result_position": position_value,
            "latest_result_class_total": class_total_value,
            "latest_result_position_summary": _position_summary(position_value, class_total_value) if latest else "",
            "latest_result_exam_name": _safe_name(getattr(latest_window, "exam_type", None)) if latest_window else "",
            "latest_result_term_name": _safe_name(getattr(latest_window, "term", None)) if latest_window else "",
            "latest_result_session_name": _safe_name(getattr(latest_window, "session", None)) if latest_window else "",
            "latest_result_window_name": getattr(latest_window, "name", "") if latest_window else "",
            "latest_result_detail_url": (
                reverse("parents:result-detail", args=[student.id, latest_window.id])
                if latest_window else ""
            ),
            "has_new_result": bool(latest),
        }
        children_cards.append(child_card)
        recent_rows.extend(_recent_rows_for_student(student, limit=3))

    recent_rows.sort(key=lambda row: (row.get("window_id") or 0), reverse=True)

    first_student = get_first_parent_student(parent)
    visible_forums = list(parent_visible_forums_qs(parent)[:6])

    class_forum_cards = []
    for forum in visible_forums:
        try:
            posts_count = forum.topics.filter(is_deleted=False, is_hidden=False).count()
        except Exception:
            posts_count = 0

        try:
            members_count = classmates_for_student(first_student, include_self=True).count() if first_student else 0
        except Exception:
            members_count = 0

        class_forum_cards.append(
            {
                "forum": forum,
                "title": getattr(forum, "title", "") or "Forum ya darasa",
                "description": getattr(forum, "description", "") or "Forum ya darasa.",
                "posts_count": posts_count,
                "members_count": members_count,
                "allow_parent_topics": getattr(forum, "allow_parent_topics", True),
                "allow_parent_replies": getattr(forum, "allow_parent_replies", True),
                "url": reverse("parents:forum-index"),
            }
        )

    notification_items = list(parent_notifications_qs(parent, unread_only=True)[:6])
    recent_forum_topics = list(parent_visible_forum_topics_qs(parent)[:6])

    context = {
        **nav,
        "active_tab": "home",
        "children_cards": children_cards,
        "recent_rows": recent_rows[:8],
        "recent_forum_topics": recent_forum_topics,
        "notification_items": notification_items,
        "class_forum_cards": class_forum_cards,
        "class_forum_count": len(class_forum_cards),
        "unread_notifications": nav.get("notification_count", 0),
        "mobile_title": "Dashibodi ya Mzazi",
        "mobile_subtitle": "Watoto, matokeo, chats, challenges, forum na notifications",
    }
    return render(request, "parents/dashboard.html", context)


# ============================================================
# STUDENT DETAIL
# ============================================================


@login_required
def parent_student_detail(request: HttpRequest, student_id: int) -> HttpResponse:
    student = _owned_student_or_404(request, student_id)
    parent = _parent_or_403(request)
    nav = _set_nav_context(request, parent, current_student=student, active_tab="student")

    current_session = AcademicSession.objects.filter(current=True).first() if AcademicSession else None
    term_assignments = StudentTermAssignment.objects.none()
    if current_session:
        term_assignments = (
            StudentTermAssignment.objects.filter(
                student=student,
                academic_session=current_session,
            )
            .select_related("academic_term", "academic_session")
            .order_by("-assigned_date")
        )

    payments = Invoice.objects.filter(student=student).order_by("-id")[:8] if Invoice else []
    latest = latest_published_aggregate_for_student(student)

    teacher_subject_rows = []
    try:
        for subject in student_subjects(student):
            teachers = []
            for ta in subject_teachers_for_student(student, subject=subject):
                staff = getattr(ta, "staff", None)
                teacher_name = " ".join(
                    [
                        str(getattr(staff, "firstname", "") or getattr(staff, "first_name", "")).strip(),
                        str(getattr(staff, "surname", "") or getattr(staff, "last_name", "")).strip(),
                    ]
                ).strip() or str(staff or "—")
                teachers.append({"assignment": ta, "teacher_name": teacher_name})
            teacher_subject_rows.append({"subject": subject, "teachers": teachers})
    except Exception:
        teacher_subject_rows = []

    context = {
        **nav,
        "active_tab": "student",
        "student": student,
        "student_name": student_display_name(student),
        "student_initial": _student_initial(student),
        "payments": payments,
        "term_assignments": term_assignments,
        "current_session": current_session,
        "latest_result": latest,
        "latest_result_average": _aggregate_average(latest) if latest else None,
        "teacher_subject_rows": teacher_subject_rows,
        "history_url": reverse("parents:student-history", args=[student.id]),
        "messages_url": reverse("parents:messages", args=[student.id]),
        "chat_home_url": safe_reverse("parents:chat-home", student_id=student.id),
        "challenge_url": safe_reverse("parents:challenge-home", student_id=student.id),
        "mobile_title": student_display_name(student),
        "mobile_subtitle": "Taarifa ya mwanafunzi",
    }
    return render(request, "parents/student_detail.html", context)


# ============================================================
# STUDENT HISTORY
# ============================================================


@login_required
def parent_student_history(request: HttpRequest, student_id: int) -> HttpResponse:
    student = _owned_student_or_404(request, student_id)
    parent = _parent_or_403(request)
    nav = _set_nav_context(request, parent, current_student=student, active_tab="student")

    history_rows = []
    for agg in _published_aggregates_for_student(student):
        window = agg.window
        position_value = _aggregate_position(agg)
        class_total = _window_class_total_for_student(student, aggregate=agg)
        history_rows.append(
            {
                "aggregate_id": agg.id,
                "window_id": window.id,
                "window_name": getattr(window, "name", "") or _safe_name(getattr(window, "exam_type", None)),
                "session_name": _safe_name(getattr(window, "session", None)),
                "term_name": _safe_name(getattr(window, "term", None)),
                "exam_name": _safe_name(getattr(window, "exam_type", None)),
                "average": _aggregate_average(agg),
                "total_score": getattr(agg, "total_score", None),
                "subject_count": getattr(agg, "subject_count", None),
                "letter": _aggregate_letter(agg),
                "position": position_value,
                "class_total": class_total,
                "position_summary": _position_summary(position_value, class_total),
                "remark": getattr(agg, "remarks", ""),
                "detail_url": reverse("parents:result-detail", args=[student.id, window.id]),
                "messages_url": _append_query(reverse("parents:messages", args=[student.id]), window=window.id),
                "chat_create_url": _append_query(
                    safe_reverse("parents:school-chat-create", student_id=student.id),
                    window=window.id,
                ),
                "challenge_url": _append_query(
                    safe_reverse("parents:challenge-create", student_id=student.id),
                    window=window.id,
                ),
            }
        )

    page_obj = _paginate(request, history_rows, per_page=10)
    context = {
        **nav,
        "active_tab": "student",
        "student": student,
        "student_name": student_display_name(student),
        "student_initial": _student_initial(student),
        "history_rows": page_obj.object_list,
        "page_obj": page_obj,
        "mobile_title": student_display_name(student),
        "mobile_subtitle": "Historia ya matokeo",
    }
    return render(request, "parents/history.html", context)


# ============================================================
# RESULT DETAIL
# ============================================================


@login_required
def parent_result_detail(request: HttpRequest, student_id: int, window_id: int) -> HttpResponse:
    student = _owned_student_or_404(request, student_id)
    parent = _parent_or_403(request)
    nav = _set_nav_context(request, parent, current_student=student, active_tab="student")

    aggregate = get_object_or_404(_published_aggregates_for_student(student), window_id=window_id)
    subject_qs = (
        ResultSubjectAggregate.objects.filter(aggregate=aggregate)
        .select_related("subject")
        .order_by("subject__name")
    )

    subject_rows = []
    passed_count = 0
    failed_count = 0
    total_points = D("0.00")

    for row in subject_qs:
        letter = getattr(row, "letter", None) or getattr(row, "grade", None) or ""
        score_value = getattr(row, "score", None) or getattr(row, "marks", None) or getattr(row, "total", None)
        points = getattr(row, "points", None)
        try:
            total_points += D(str(points or 0))
        except Exception:
            pass

        if (letter or "").upper() in {"A", "B", "C", "D"}:
            passed_count += 1
        else:
            failed_count += 1

        teacher_links = []
        try:
            for ta in subject_teachers_for_student(student, subject=row.subject):
                staff = getattr(ta, "staff", None)
                teacher_name = " ".join(
                    [
                        str(getattr(staff, "firstname", "") or getattr(staff, "first_name", "")).strip(),
                        str(getattr(staff, "surname", "") or getattr(staff, "last_name", "")).strip(),
                    ]
                ).strip() if staff else "—"
                teacher_links.append(
                    {
                        "teacher_name": teacher_name or "—",
                        "chat_create_url": _append_query(
                            safe_reverse("parents:school-chat-create", student_id=student.id),
                            window=aggregate.window_id,
                            subject=row.subject_id,
                        ),
                    }
                )
        except Exception:
            teacher_links = []

        subject_rows.append(
            {
                "subject_id": row.subject_id,
                "subject_name": getattr(row.subject, "name", str(row.subject)),
                "score": score_value,
                "letter": letter,
                "points": getattr(row, "points", None),
                "status": _result_status_label(letter),
                "teacher_links": teacher_links,
            }
        )

    history = list(_published_aggregates_for_student(student))
    index = next((i for i, item in enumerate(history) if item.id == aggregate.id), None)
    newer_url = (
        reverse("parents:result-detail", args=[student.id, history[index - 1].window_id])
        if index is not None and index > 0 else ""
    )
    older_url = (
        reverse("parents:result-detail", args=[student.id, history[index + 1].window_id])
        if index is not None and index < len(history) - 1 else ""
    )

    position_value = _aggregate_position(aggregate)
    class_total = _window_class_total_for_student(student, aggregate=aggregate)

    context = {
        **nav,
        "active_tab": "student",
        "student": student,
        "student_name": student_display_name(student),
        "student_initial": _student_initial(student),
        "window": aggregate.window,
        "aggregate": aggregate,
        "subject_rows": subject_rows,
        "summary": {
            "subject_count": getattr(aggregate, "subject_count", None),
            "total_score": getattr(aggregate, "total_score", None),
            "average": _aggregate_average(aggregate),
            "points": total_points,
            "letter": _aggregate_letter(aggregate),
            "position": position_value,
            "class_total": class_total,
            "position_summary": _position_summary(position_value, class_total),
            "remark": getattr(aggregate, "remarks", "") or _result_status_label(_aggregate_letter(aggregate)),
            "passed_count": passed_count,
            "failed_count": failed_count,
        },
        "history_url": reverse("parents:student-history", args=[student.id]),
        "messages_url": _append_query(reverse("parents:messages", args=[student.id]), window=aggregate.window_id),
        "chat_create_url": safe_reverse("parents:school-chat-create", student_id=student.id),
        "challenge_create_url": safe_reverse("parents:challenge-create", student_id=student.id),
        "newer_url": newer_url,
        "older_url": older_url,
        "mobile_title": student_display_name(student),
        "mobile_subtitle": _safe_name(getattr(aggregate.window, "exam_type", None)),
    }
    return render(request, "parents/result_detail.html", context)


# ============================================================
# MESSAGE HUB
# ============================================================


@login_required
def parent_messages(request: HttpRequest, student_id: int) -> HttpResponse:
    parent = _parent_or_403(request)
    student = _owned_student_or_404(request, student_id)
    nav = _set_nav_context(request, parent, current_student=student, active_tab="messages")

    selected_window = _window_from_request_for_student(student, request)

    academic_messages = list(_academic_answers_qs(student, selected_window=selected_window))
    teacher_messages = list(
        StudentComments.objects.filter(student=student, parent=parent).order_by("date_commented", "id")
    )

    academic_form = ParentCommentsForm()
    teacher_form = StudentCommentsForm()
    _style_parent_message_forms(academic_form, teacher_form)

    academic_unread = _academic_unread_count_for_student(student, selected_window=selected_window)
    teacher_unread = 0

    context = {
        **nav,
        "active_tab": "messages",
        "student": student,
        "student_name": student_display_name(student),
        "student_initial": _student_initial(student),
        "selected_window": selected_window,
        "academic_messages": academic_messages,
        "teacher_messages": teacher_messages,
        "academic_form": academic_form,
        "teacher_form": teacher_form,
        "academic_unread": academic_unread,
        "teacher_unread": teacher_unread,
        "academic_send_url": reverse("parents:send-academic-message", args=[student.id]),
        "teacher_send_url": reverse("parents:send-class-teacher-message", args=[student.id]),
        "chat_home_url": safe_reverse("parents:chat-home", student_id=student.id),
        "challenge_home_url": safe_reverse("parents:challenge-home", student_id=student.id),
        "mobile_title": student_display_name(student),
        "mobile_subtitle": "Academic na class teacher messages",
    }
    return render(request, "parents/messages.html", context)


@login_required
def send_academic_message(request: HttpRequest, student_id: int):
    parent = _parent_or_403(request)
    student = _owned_student_or_404(request, student_id)
    selected_window = _window_from_request_for_student(student, request)

    if request.method != "POST":
        return _redirect_messages(student, selected_window)

    form = ParentCommentsForm(request.POST, request.FILES)
    if not form.is_valid():
        return _send_legacy_message_response(
            request,
            ok=False,
            message_text="Tafadhali sahihisha makosa kwenye fomu.",
            student=student,
            selected_window=selected_window,
            errors=form.errors,
            status=400,
        )

    try:
        msg = form.save(commit=False)
        msg.parent = parent
        msg.student = student
        if selected_window:
            try:
                msg.session = selected_window.session
                msg.term = selected_window.term
                msg.exam = selected_window.exam_type
            except Exception:
                pass
        msg.save()
        nav_count = compute_parent_nav_counts(parent).get("messages", 0)
        return _send_legacy_message_response(
            request,
            ok=True,
            message_text="Ujumbe umetumwa kwa Academic.",
            student=student,
            selected_window=selected_window,
            payload={
                "nav_message_count": nav_count,
                "channel": "academic",
                "message": {
                    "id": msg.id,
                    "body": getattr(msg, "comment", "") or "",
                    "audio_url": _safe_file_url(getattr(msg, "audio_comment", None)),
                    "created_at": timezone.localtime(getattr(msg, "date_commented", timezone.now())).strftime("%d %b • %H:%M"),
                    "sender": "You",
                    "state": "sent",
                },
            },
        )
    except Exception as exc:
        return _send_legacy_message_response(
            request,
            ok=False,
            message_text=(f"Kuna hitilafu ya backend: {str(exc)}" if _is_ajax(request) else "Kuna hitilafu wakati wa kutuma ujumbe."),
            student=student,
            selected_window=selected_window,
            status=500,
        )


@login_required
def send_class_teacher_message(request: HttpRequest, student_id: int):
    parent = _parent_or_403(request)
    student = _owned_student_or_404(request, student_id)
    selected_window = _window_from_request_for_student(student, request)

    if request.method != "POST":
        return _redirect_messages(student, selected_window)

    form = StudentCommentsForm(request.POST, request.FILES)
    if not form.is_valid():
        return _send_legacy_message_response(
            request,
            ok=False,
            message_text="Tafadhali sahihisha makosa kwenye fomu.",
            student=student,
            selected_window=selected_window,
            errors=form.errors,
            status=400,
        )

    try:
        msg = form.save(commit=False)
        msg.parent = parent
        msg.student = student
        msg.save()
        nav_count = compute_parent_nav_counts(parent).get("messages", 0)
        return _send_legacy_message_response(
            request,
            ok=True,
            message_text="Ujumbe umetumwa kwa Class Teacher.",
            student=student,
            selected_window=selected_window,
            payload={
                "nav_message_count": nav_count,
                "channel": "teacher",
                "message": {
                    "id": msg.id,
                    "body": getattr(msg, "comment", "") or "",
                    "audio_url": _safe_file_url(getattr(msg, "audio_comment", None)),
                    "created_at": timezone.localtime(getattr(msg, "date_commented", timezone.now())).strftime("%d %b • %H:%M"),
                    "sender": "You",
                    "state": "sent",
                },
            },
        )
    except Exception as exc:
        return _send_legacy_message_response(
            request,
            ok=False,
            message_text=(f"Kuna hitilafu ya backend: {str(exc)}" if _is_ajax(request) else "Kuna hitilafu wakati wa kutuma ujumbe."),
            student=student,
            selected_window=selected_window,
            status=500,
        )


# ============================================================
# LIVE CHAT
# ============================================================


@login_required
def parent_chat_home(request: HttpRequest, student_id: int) -> HttpResponse:
    parent = _parent_or_403(request)
    student = _owned_student_or_404(request, student_id)
    nav = _set_nav_context(request, parent, current_student=student, active_tab="threads")

    room_cards = []
    for room in list(_school_rooms_for_student(parent, student)) + list(_parent_rooms_for_student(parent, student)):
        participant = _resolve_room_participant(room, parent, request.user)
        room_cards.append(_room_card(room, participant, parent))

    room_cards.sort(key=lambda item: item["last_message_at"] or timezone.now(), reverse=True)

    context = {
        **nav,
        "active_tab": "threads",
        "student": student,
        "student_name": student_display_name(student),
        "student_initial": _student_initial(student),
        "room_cards": room_cards,
        "available_parents": available_parents_for_private_chat(parent, student=student),
        "school_chat_create_url": safe_reverse("parents:school-chat-create", student_id=student.id),
        "parent_chat_create_url": safe_reverse("parents:parent-chat-create", student_id=student.id),
        "messages_url": reverse("parents:messages", args=[student.id]),
        "mobile_title": student_display_name(student),
        "mobile_subtitle": "Private chats za shule na wazazi wengine",
    }
    return render(request, "parents/chat/home.html", context)


@login_required
def parent_school_chat_create(request: HttpRequest, student_id: int) -> HttpResponse:
    parent = _parent_or_403(request)
    student = _owned_student_or_404(request, student_id)
    nav = _set_nav_context(request, parent, current_student=student, active_tab="threads")

    initial = {"student": student.pk}
    if str(request.GET.get("subject", "")).isdigit():
        initial["subject"] = int(request.GET.get("subject"))
    if str(request.GET.get("window", "")).isdigit():
        initial["exam_window"] = int(request.GET.get("window"))

    if request.method == "POST":
        form = ParentSchoolChatRoomOpenForm(
            request.POST,
            request.FILES,
            parent=parent,
            sender_user=request.user,
            initial=initial,
        )
        if form.is_valid():
            room, _message = form.save()
            messages.success(request, "Mazungumzo yamefunguliwa na ujumbe umetumwa.")
            return redirect("parents:chat-room-detail", room_id=room.id)
        messages.error(request, "Tafadhali sahihisha makosa kwenye form.")
    else:
        form = ParentSchoolChatRoomOpenForm(parent=parent, sender_user=request.user, initial=initial)

    context = {
        **nav,
        "active_tab": "threads",
        "student": student,
        "form": form,
        "back_url": safe_reverse("parents:chat-home", student_id=student.id) or safe_reverse("parents:dashboard"),
        "mobile_title": student_display_name(student),
        "mobile_subtitle": "Fungua chat mpya na shule",
    }
    return render(request, "parents/chat/create_school.html", context)


@login_required
def parent_parent_chat_create(request: HttpRequest, student_id: Optional[int] = None) -> HttpResponse:
    parent = _parent_or_403(request)
    student = None
    if student_id is not None:
        student = _owned_student_or_404(request, student_id)

    nav = _set_nav_context(request, parent, current_student=student or get_first_parent_student(parent), active_tab="threads")
    initial = {}
    if student:
        initial["student"] = student.pk

    raw_target = request.GET.get("target_parent") or request.POST.get("target_parent")
    if raw_target and str(raw_target).isdigit():
        initial["target_parent"] = int(raw_target)

    if request.method == "POST":
        form = ParentParentPrivateChatOpenForm(
            request.POST,
            request.FILES,
            parent=parent,
            sender_user=request.user,
            initial=initial,
        )
        if form.is_valid():
            room, _message = form.save()
            messages.success(request, "Private chat imefunguliwa na ujumbe umetumwa.")
            return redirect("parents:chat-room-detail", room_id=room.id)
        messages.error(request, "Tafadhali sahihisha makosa kwenye form.")
    else:
        form = ParentParentPrivateChatOpenForm(parent=parent, sender_user=request.user, initial=initial)

    context = {
        **nav,
        "active_tab": "threads",
        "student": student,
        "form": form,
        "back_url": (
            safe_reverse("parents:chat-home", student_id=student.id)
            if student else safe_reverse("parents:dashboard")
        ),
        "mobile_title": "Parent to Parent Chat",
        "mobile_subtitle": "Anza mazungumzo binafsi na mzazi mwingine",
    }
    return render(request, "parents/chat/create_parent.html", context)


@login_required
def parent_parent_chat_start(request: HttpRequest, target_parent_id: int, student_id: Optional[int] = None):
    parent = _parent_or_403(request)
    student = None
    if student_id is not None:
        student = _owned_student_or_404(request, student_id)

    target_parent = get_object_or_404(ParentUser, pk=target_parent_id)
    room = _find_parent_parent_room(parent, target_parent, student=student)
    if room:
        return redirect("parents:chat-room-detail", room_id=room.id)

    url = safe_reverse("parents:parent-chat-create", student_id=student.id) if student else safe_reverse("parents:parent-chat-create-global")
    return redirect(_append_query(url, target_parent=target_parent.id))


@login_required
def parent_chat_room_detail(request: HttpRequest, room_id: int) -> HttpResponse:
    room, participant, student = _room_or_404_for_parent(request, room_id)
    parent = _parent_or_403(request)
    nav = _set_nav_context(request, parent, current_student=student or get_first_parent_student(parent), active_tab="threads")

    messages_qs = parent_chat_messages_qs(room).select_related(
        "sender_user",
        "sender_parent",
        "sender_staff",
        "reply_to",
    ).prefetch_related("attachments")

    send_form = ParentChatMessageSendForm(
        room=room,
        sender_participant=participant,
        sender_user=request.user,
    )

    _mark_room_notifications_as_read(room, parent)

    latest_message = messages_qs.order_by("-id").first()
    if latest_message:
        try:
            ParentChatMarkReadForm(
                {"message_id": latest_message.id},
                room=room,
                participant=participant,
            ).save()
        except Exception:
            pass

    context = {
        **nav,
        "active_tab": "threads",
        "student": student,
        "room": room,
        "participant": participant,
        "messages_qs": messages_qs,
        "send_form": send_form,
        "send_url": reverse("parents:chat-send-message", args=[room.id]),
        "mark_read_url": reverse("parents:chat-mark-read", args=[room.id]),
        "back_url": (
            safe_reverse("parents:chat-home", student_id=student.id)
            if student else safe_reverse("parents:dashboard")
        ),
        "mobile_title": room_display_title(room, parent),
        "mobile_subtitle": room.get_room_type_display(),
    }
    return render(request, "parents/chat/detail.html", context)


@login_required
def parent_chat_send_message(request: HttpRequest, room_id: int):
    room, participant, student = _room_or_404_for_parent(request, room_id)
    if request.method != "POST":
        return redirect("parents:chat-room-detail", room_id=room.id)

    form = ParentChatMessageSendForm(
        request.POST,
        request.FILES,
        room=room,
        sender_participant=participant,
        sender_user=request.user,
    )
    if form.is_valid():
        message_obj = form.save()
        if _is_ajax(request):
            return _json_ok(
                message_id=message_obj.id,
                body=message_obj.body,
                room_id=room.id,
            )
        messages.success(request, "Ujumbe umetumwa.")
        return redirect("parents:chat-room-detail", room_id=room.id)

    if _is_ajax(request):
        return _json_error("Tafadhali sahihisha makosa kwenye form.", errors=form.errors, status=400)

    parent = _parent_or_403(request)
    nav = _set_nav_context(request, parent, current_student=student or get_first_parent_student(parent), active_tab="threads")
    messages_qs = parent_chat_messages_qs(room).select_related(
        "sender_user",
        "sender_parent",
        "sender_staff",
        "reply_to",
    ).prefetch_related("attachments")

    context = {
        **nav,
        "active_tab": "threads",
        "student": student,
        "room": room,
        "participant": participant,
        "messages_qs": messages_qs,
        "send_form": form,
        "send_url": reverse("parents:chat-send-message", args=[room.id]),
        "mark_read_url": reverse("parents:chat-mark-read", args=[room.id]),
        "back_url": (
            safe_reverse("parents:chat-home", student_id=student.id)
            if student else safe_reverse("parents:dashboard")
        ),
        "mobile_title": room_display_title(room, parent),
        "mobile_subtitle": room.get_room_type_display(),
    }
    messages.error(request, "Tafadhali sahihisha makosa kwenye form.")
    return render(request, "parents/chat/detail.html", context)


@login_required
def parent_chat_mark_read(request: HttpRequest, room_id: int):
    room, participant, _student = _room_or_404_for_parent(request, room_id)
    if request.method != "POST":
        return redirect("parents:chat-room-detail", room_id=room.id)

    post_data = request.POST.copy()
    if not _trim(post_data.get("message_id")):
        latest_message = parent_chat_messages_qs(room).order_by("-id").first()
        if latest_message:
            post_data["message_id"] = str(latest_message.id)

    form = ParentChatMarkReadForm(post_data, room=room, participant=participant)
    if form.is_valid():
        result = form.save()
        if _is_ajax(request):
            return _json_ok(message_id=result.upto_message.id)
        return redirect("parents:chat-room-detail", room_id=room.id)

    if _is_ajax(request):
        return _json_error("Imeshindikana ku-mark read.", errors=form.errors, status=400)

    messages.error(request, "Imeshindikana ku-mark read.")
    return redirect("parents:chat-room-detail", room_id=room.id)


# ============================================================
# CHALLENGE CASES
# ============================================================


@login_required
def parent_challenge_home(request: HttpRequest, student_id: int) -> HttpResponse:
    parent = _parent_or_403(request)
    student = _owned_student_or_404(request, student_id)
    nav = _set_nav_context(request, parent, current_student=student, active_tab="challenges")

    closed_statuses = [
        ParentChallengeCase.Status.RESOLVED,
        ParentChallengeCase.Status.CLOSED,
        ParentChallengeCase.Status.DISMISSED,
    ]

    cases = (
        parent_challenges_qs(parent)
        .filter(student=student)
        .select_related("subject", "assigned_staff", "chat_room")
        .order_by("-opened_at", "-id")
    )

    open_count = cases.exclude(status__in=closed_statuses).count()
    page_obj = _paginate(request, cases, per_page=10)

    context = {
        **nav,
        "active_tab": "challenges",
        "student": student,
        "student_name": student_display_name(student),
        "student_initial": _student_initial(student),
        "cases": page_obj.object_list,
        "page_obj": page_obj,
        "open_count": open_count,
        "create_url": safe_reverse("parents:challenge-create", student_id=student.id),
        "mobile_title": student_display_name(student),
        "mobile_subtitle": "Challenges na ufuatiliaji wa hoja",
    }
    return render(request, "parents/challenges/home.html", context)


@login_required
def parent_challenge_create(request: HttpRequest, student_id: int) -> HttpResponse:
    parent = _parent_or_403(request)
    student = _owned_student_or_404(request, student_id)
    nav = _set_nav_context(request, parent, current_student=student, active_tab="challenges")

    initial = {"student": student.pk}
    if str(request.GET.get("subject", "")).isdigit():
        initial["subject"] = int(request.GET.get("subject"))
    if str(request.GET.get("window", "")).isdigit():
        initial["exam_window"] = int(request.GET.get("window"))

    if request.method == "POST":
        form = ParentChallengeCaseForm(
            request.POST,
            request.FILES,
            parent=parent,
            opened_by=request.user,
            initial=initial,
        )
        if form.is_valid():
            case = form.save()
            messages.success(request, "Challenge imefunguliwa vizuri.")
            return redirect("parents:challenge-detail", case_id=case.id)
        messages.error(request, "Tafadhali sahihisha makosa kwenye form.")
    else:
        form = ParentChallengeCaseForm(parent=parent, opened_by=request.user, initial=initial)

    context = {
        **nav,
        "active_tab": "challenges",
        "student": student,
        "form": form,
        "back_url": safe_reverse("parents:challenge-home", student_id=student.id) or safe_reverse("parents:dashboard"),
        "mobile_title": student_display_name(student),
        "mobile_subtitle": "Fungua challenge mpya",
    }
    return render(request, "parents/challenges/create.html", context)


@login_required
def parent_challenge_detail(request: HttpRequest, case_id: int) -> HttpResponse:
    parent = _parent_or_403(request)
    case = get_object_or_404(
        parent_challenges_qs(parent).select_related(
            "student",
            "subject",
            "assigned_staff",
            "chat_room",
        ),
        pk=case_id,
    )
    student = getattr(case, "student", None)
    if student and not parent_owns_student(parent, student):
        raise PermissionDenied("Huna ruhusa ya kuona challenge hii.")

    nav = _set_nav_context(request, parent, current_student=student or get_first_parent_student(parent), active_tab="challenges")

    now = timezone.now()
    parent_notifications_qs(parent, unread_only=True).filter(
        challenge_case=case,
        category=ParentNotification.Category.CHALLENGE_UPDATE,
    ).update(
        is_read=True,
        read_at=now,
        cleared_from_counter_at=now,
        delivery_state=ParentNotification.DeliveryState.READ,
    )

    context = {
        **nav,
        "active_tab": "challenges",
        "student": student,
        "student_name": student_display_name(student) if student else "",
        "student_initial": _student_initial(student) if student else "C",
        "case": case,
        "events": case.events.order_by("created_at", "id"),
        "evidence_files": case.evidence_files.order_by("created_at", "id"),
        "room": case.chat_room,
        "room_url": reverse("parents:chat-room-detail", args=[case.chat_room.id]) if case.chat_room_id else "",
        "back_url": (
            safe_reverse("parents:challenge-home", student_id=student.id)
            if student else safe_reverse("parents:dashboard")
        ),
        "mobile_title": getattr(case, "title", None) or "Challenge",
        "mobile_subtitle": _safe_name(getattr(case, "subject", None), "Ufuatiliaji wa hoja"),
    }
    return render(request, "parents/challenges/detail.html", context)


# ============================================================
# FORUM
# ============================================================


@login_required
def parent_forum_index(request: HttpRequest) -> HttpResponse:
    parent = _parent_or_403(request)
    nav = _set_nav_context(request, parent, current_student=get_first_parent_student(parent), active_tab="forum")

    forums_qs = parent_visible_forums_qs(parent)
    forums = list(forums_qs)

    selected_forum = None
    raw_forum_id = request.GET.get("forum") or request.POST.get("forum")
    if raw_forum_id and str(raw_forum_id).isdigit():
        selected_forum = next(
            (item for item in forums if getattr(item, "id", None) == int(raw_forum_id)),
            None,
        )

    if not selected_forum and forums:
        selected_forum = forums[0]

    if request.method == "POST":
        topic_form = ParentForumTopicForm(
            request.POST,
            request.FILES,
            parent=parent,
            created_by=request.user,
        )
        if not selected_forum:
            messages.error(request, "Hakuna forum inayopatikana kwa sasa.")
        elif not _forum_allows_parent_topics(selected_forum):
            messages.error(request, "Forum hii hairuhusu wazazi kuanzisha topic mpya.")
        elif topic_form.is_valid():
            topic = topic_form.save()
            messages.success(request, "Post yako imechapishwa.")
            return redirect("parents:forum-topic-detail", topic_id=topic.id)
        else:
            messages.error(request, "Tafadhali sahihisha makosa kwenye form.")
    else:
        topic_form = ParentForumTopicForm(parent=parent, created_by=request.user, initial={"forum": getattr(selected_forum, "id", None)})

    topics_qs = parent_visible_forum_topics_qs(parent)

    q = _trim(request.GET.get("q"))
    topics_qs = _safe_forum_topic_search_qs(topics_qs, q)

    if selected_forum:
        try:
            topics_qs = topics_qs.filter(forum=selected_forum)
        except Exception:
            try:
                topics_qs = topics_qs.filter(forum_id=selected_forum.id)
            except Exception:
                pass

    try:
        topics_qs = topics_qs.select_related(
            "forum",
            "forum__student_class",
            "forum__subject",
            "created_by_parent",
            "created_by",
        )
    except Exception:
        pass

    try:
        topics_qs = topics_qs.order_by("-is_pinned", "-last_activity_at", "-id")
    except Exception:
        try:
            topics_qs = topics_qs.order_by("-last_activity_at", "-id")
        except Exception:
            try:
                topics_qs = topics_qs.order_by("-created_at", "-id")
            except Exception:
                topics_qs = topics_qs.order_by("-id")

    page_obj = _paginate(request, topics_qs, per_page=10)

    forum_cards = [_forum_card(item) for item in forums]
    topic_cards = [_topic_card(item) for item in page_obj.object_list]
    selected_forum_card = _forum_card(selected_forum) if selected_forum else None

    context = {
        **nav,
        "active_tab": "forum",
        "forums": forums,
        "forum_cards": forum_cards,
        "selected_forum": selected_forum,
        "selected_forum_card": selected_forum_card,
        "topic_form": topic_form,
        "topics": page_obj.object_list,
        "topic_cards": topic_cards,
        "page_obj": page_obj,
        "q": q,
        "can_create_topic": _forum_allows_parent_topics(selected_forum),
        "create_topic_url": _append_query(
            safe_reverse("parents:forum-topic-create"),
            forum=getattr(selected_forum, "id", None),
        ) if selected_forum else safe_reverse("parents:forum-topic-create"),
        "messages_url": safe_reverse("parents:messages", student_id=getattr(nav.get("current_student"), "id", None)) if nav.get("current_student") else "",
        "announcement_index_url": safe_reverse("parents:announcement-index"),
        "challenge_home_url": safe_reverse(
            "parents:challenge-home",
            student_id=getattr(nav.get("current_student"), "id", None),
        ) if nav.get("current_student") else "",
        "back_url": safe_reverse("parents:dashboard"),
        "mobile_title": "Forum ya Wazazi",
        "mobile_subtitle": "Posts na comments za wazazi",
    }
    return render(request, "parents/forum/index.html", context)


@login_required
def parent_forum_topic_create(request: HttpRequest) -> HttpResponse:
    parent = _parent_or_403(request)
    current_student = get_first_parent_student(parent)
    nav = _set_nav_context(request, parent, current_student=current_student, active_tab="forum")

    available_forums = parent_visible_forums_qs(parent)

    raw_forum_id = request.GET.get("forum") or request.POST.get("forum")
    selected_forum = None
    if raw_forum_id and str(raw_forum_id).isdigit():
        selected_forum = available_forums.filter(pk=int(raw_forum_id)).first()
    if not selected_forum:
        selected_forum = available_forums.first()

    if not selected_forum:
        messages.error(request, "Hakuna forum inayopatikana kwa sasa.")
        return redirect(safe_reverse("parents:dashboard") or "/")

    if not _forum_allows_parent_topics(selected_forum) and request.method != "POST":
        messages.error(request, "Forum hii hairuhusu wazazi kuanzisha topic mpya.")
        return redirect(safe_reverse("parents:forum-index") or safe_reverse("parents:dashboard") or "/")

    if request.method == "POST":
        form = ParentForumTopicForm(
            request.POST,
            request.FILES,
            parent=parent,
            created_by=request.user,
        )
        if not _forum_allows_parent_topics(selected_forum):
            messages.error(request, "Forum hii hairuhusu wazazi kuanzisha topic mpya.")
        elif form.is_valid():
            topic = form.save()
            messages.success(request, "Post ya forum imechapishwa.")
            return redirect("parents:forum-topic-detail", topic_id=topic.id)
        else:
            messages.error(request, "Tafadhali sahihisha makosa kwenye form.")
    else:
        form = ParentForumTopicForm(parent=parent, created_by=request.user, initial={"forum": selected_forum.id})

    context = {
        **nav,
        "active_tab": "forum",
        "form": form,
        "forum": selected_forum,
        "forums": available_forums,
        "back_url": safe_reverse("parents:forum-index") or safe_reverse("parents:dashboard"),
        "mobile_title": "Forum ya Wazazi",
        "mobile_subtitle": "Andika post mpya",
    }
    return render(request, "parents/forum/create.html", context)


@login_required
def parent_forum_topic_detail(request: HttpRequest, topic_id: int) -> HttpResponse:
    parent = _parent_or_403(request)
    nav = _set_nav_context(request, parent, current_student=get_first_parent_student(parent), active_tab="forum")

    topic = get_object_or_404(
        parent_visible_forum_topics_qs(parent).select_related(
            "forum",
            "forum__academic_forum",
            "forum__student_class",
            "forum__subject",
            "created_by_parent",
            "created_by",
        ),
        pk=topic_id,
        is_active=True,
    )

    replies = parent_forum_replies_qs(topic)
    reply_form = ParentForumReplyForm(parent=parent, sender=request.user, topic=topic)
    reaction_form = ParentForumReactionForm(parent=parent, topic=topic)

    now = timezone.now()
    parent_notifications_qs(parent, unread_only=True).filter(
        forum_topic=topic,
        category=ParentNotification.Category.FORUM_REPLY,
    ).update(
        is_read=True,
        read_at=now,
        cleared_from_counter_at=now,
        delivery_state=ParentNotification.DeliveryState.READ,
    )

    context = {
        **nav,
        "active_tab": "forum",
        "topic": topic,
        "replies": replies,
        "reply_form": reply_form,
        "reaction_form": reaction_form,
        "reply_url": safe_reverse("parents:forum-reply", topic_id=topic.id),
        "can_parent_reply": _forum_allows_parent_replies(topic.forum),
        "back_url": safe_reverse("parents:forum-index") or safe_reverse("parents:dashboard"),
        "mobile_title": "Forum Post",
        "mobile_subtitle": "Comments za wazazi",
    }
    return render(request, "parents/forum/detail.html", context)


@login_required
def parent_forum_reply(request: HttpRequest, topic_id: int) -> HttpResponse:
    parent = _parent_or_403(request)
    topic = get_object_or_404(
        parent_visible_forum_topics_qs(parent),
        pk=topic_id,
        is_active=True,
    )

    if request.method != "POST":
        return redirect("parents:forum-topic-detail", topic_id=topic.id)

    if not _forum_allows_parent_replies(topic.forum):
        messages.error(request, "Forum hii hairuhusu replies za wazazi kwa sasa.")
        return redirect("parents:forum-topic-detail", topic_id=topic.id)

    form = ParentForumReplyForm(request.POST, request.FILES, parent=parent, sender=request.user, topic=topic)
    if form.is_valid():
        form.save()
        messages.success(request, "Comment yako imehifadhiwa.")
    else:
        messages.error(request, "Tafadhali sahihisha makosa kwenye reply form.")
    return redirect("parents:forum-topic-detail", topic_id=topic.id)


@login_required
def parent_forum_report_topic(request: HttpRequest, topic_id: int) -> HttpResponse:
    parent = _parent_or_403(request)
    topic = get_object_or_404(parent_visible_forum_topics_qs(parent), pk=topic_id)
    if request.method != "POST":
        return redirect("parents:forum-topic-detail", topic_id=topic.id)

    form = ParentForumReportForm(request.POST, parent=parent, topic=topic)
    if form.is_valid():
        form.save()
        messages.success(request, "Report imepokelewa.")
    else:
        messages.error(request, "Tafadhali sahihisha makosa kwenye report form.")
    return redirect("parents:forum-topic-detail", topic_id=topic.id)


@login_required
def parent_forum_report_reply(request: HttpRequest, reply_id: int) -> HttpResponse:
    parent = _parent_or_403(request)
    reply = get_object_or_404(
        ParentForumReply.objects.select_related("topic", "topic__forum"),
        pk=reply_id,
        is_deleted=False,
    )
    if request.method != "POST":
        return redirect("parents:forum-topic-detail", topic_id=reply.topic_id)

    form = ParentForumReportForm(request.POST, parent=parent, reply=reply)
    if form.is_valid():
        form.save()
        messages.success(request, "Report imepokelewa.")
    else:
        messages.error(request, "Tafadhali sahihisha makosa kwenye report form.")
    return redirect("parents:forum-topic-detail", topic_id=reply.topic_id)


# ============================================================
# ANNOUNCEMENTS
# ============================================================


@login_required
def parent_announcement_index(request: HttpRequest) -> HttpResponse:
    parent = _parent_or_403(request)
    nav = _set_nav_context(request, parent, current_student=get_first_parent_student(parent), active_tab="announcements")

    recipients_qs = parent_announcement_recipients_qs(parent)
    page_obj = _paginate(request, recipients_qs, per_page=12)

    context = {
        **nav,
        "active_tab": "announcements",
        "recipients": page_obj.object_list,
        "page_obj": page_obj,
        "mobile_title": "Matangazo",
        "mobile_subtitle": "Matangazo kutoka shule",
        "back_url": safe_reverse("parents:dashboard"),
    }
    return render(request, "parents/announcements/index.html", context)


@login_required
def parent_announcement_detail(request: HttpRequest, recipient_id: int) -> HttpResponse:
    parent = _parent_or_403(request)
    nav = _set_nav_context(request, parent, current_student=get_first_parent_student(parent), active_tab="announcements")

    recipient = get_object_or_404(
        parent_announcement_recipients_qs(parent).select_related(
            "announcement",
            "announcement__student_class",
            "announcement__subject",
        ),
        pk=recipient_id,
    )
    recipient.mark_as_read()

    context = {
        **nav,
        "active_tab": "announcements",
        "recipient": recipient,
        "announcement": recipient.announcement,
        "back_url": safe_reverse("parents:announcement-index") or safe_reverse("parents:dashboard"),
        "mobile_title": getattr(recipient.announcement, "title", "Tangazo"),
        "mobile_subtitle": "Tangazo la shule",
    }
    return render(request, "parents/announcements/detail.html", context)


# ============================================================
# NOTIFICATIONS
# ============================================================


@login_required
def parent_notification_index(request: HttpRequest) -> HttpResponse:
    parent = _parent_or_403(request)
    nav = _set_nav_context(request, parent, current_student=get_first_parent_student(parent), active_tab="notifications")

    notifications_qs = parent_notifications_qs(parent)
    page_obj = _paginate(request, notifications_qs, per_page=15)

    context = {
        **nav,
        "active_tab": "notifications",
        "notifications": page_obj.object_list,
        "page_obj": page_obj,
        "mark_all_read_url": safe_reverse("parents:notification-mark-all-read"),
        "mobile_title": "Notifications",
        "mobile_subtitle": "Alerts zote za parent portal",
        "back_url": safe_reverse("parents:dashboard"),
    }
    return render(request, "parents/notifications/index.html", context)


@login_required
def parent_notification_mark_read(request: HttpRequest, notification_id: int):
    parent = _parent_or_403(request)
    notification = get_object_or_404(parent_notifications_qs(parent), pk=notification_id)
    notification.mark_as_read()

    action_url = _trim(getattr(notification, "action_url", ""))

    if _is_ajax(request):
        return _json_ok(action_url=action_url, notification_id=notification.id)

    if action_url:
        return redirect(action_url)
    return redirect(safe_reverse("parents:notification-index") or safe_reverse("parents:dashboard") or "/")


@login_required
def parent_notification_mark_all_read(request: HttpRequest):
    parent = _parent_or_403(request)
    now = timezone.now()

    if request.method != "POST":
        if _is_ajax(request):
            return _json_error("POST required.", status=405)
        return redirect(safe_reverse("parents:notification-index") or safe_reverse("parents:dashboard") or "/")

    updated = parent_notifications_qs(parent, unread_only=True).update(
        is_read=True,
        read_at=now,
        cleared_from_counter_at=now,
        delivery_state=ParentNotification.DeliveryState.READ,
    )

    if _is_ajax(request):
        counts = compute_parent_nav_counts(parent) or {}
        return _json_ok(message="Notifications zote zimesomwa.", updated=updated, counts=counts)

    messages.success(request, "Notifications zote zimesomwa.")
    return redirect(safe_reverse("parents:notification-index") or safe_reverse("parents:dashboard") or "/")
