from __future__ import annotations

from typing import Optional

from django.conf import settings

from apps.students.models import Student

from .utils import (
    compute_parent_nav_counts,
    get_first_parent_student,
    get_parent_profile,
    get_parent_students,
    safe_reverse,
    student_display_name,
)


# ============================================================
# SMALL HELPERS
# ============================================================


def _student_initial(student: Optional[Student]) -> str:
    if not student:
        return "M"
    name = student_display_name(student)
    return name[:1].upper() if name else "M"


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


def _guess_active_tab(request) -> str:
    explicit = getattr(request, "_parent_active_tab", None) or getattr(request, "parent_active_tab", None)
    if explicit:
        return str(explicit)

    path = (getattr(request, "path", "") or "").lower()

    if "/parents/notifications" in path:
        return "notifications"
    if "/parents/announcements" in path:
        return "announcements"
    if "/parents/forum" in path:
        return "forum"
    if "/parents/challenge" in path:
        return "challenges"
    if "/parents/messages" in path:
        return "messages"
    if "/parents/chat/" in path:
        return "threads"
    if "/parents/children/" in path:
        return "student"
    if "/parents/dashboard" in path or path.rstrip("/") == "/parents":
        return "home"

    return "home"


def _build_mobile_title(active_tab: str, current_student: Optional[Student]) -> str:
    if active_tab == "messages":
        return student_display_name(current_student) if current_student else "Messages"
    if active_tab == "threads":
        return student_display_name(current_student) if current_student else "Live Chats"
    if active_tab == "challenges":
        return student_display_name(current_student) if current_student else "Challenges"
    if active_tab == "forum":
        return "Forum ya wazazi"
    if active_tab == "announcements":
        return "Matangazo"
    if active_tab == "notifications":
        return "Notifications"
    if active_tab == "student":
        return student_display_name(current_student) if current_student else "Student"
    return "Portal ya Mzazi"


def _build_mobile_subtitle(active_tab: str) -> str:
    if active_tab == "messages":
        return "Academic na class teacher messages"
    if active_tab == "threads":
        return "Realtime chats, private rooms na support threads"
    if active_tab == "challenges":
        return "Challenges, rufaa na response za shule"
    if active_tab == "forum":
        return "Majadiliano ya wazazi na jamii ya shule"
    if active_tab == "announcements":
        return "Updates na matangazo rasmi ya shule"
    if active_tab == "notifications":
        return "Bell alerts na portal activity"
    if active_tab == "student":
        return "Taarifa za mwanafunzi"
    return "Muhtasari wa portal ya mzazi"


# ============================================================
# CONTEXT PROCESSOR
# ============================================================


def parent_portal(request):
    user = getattr(request, "user", None)
    if not user or not getattr(user, "is_authenticated", False):
        return {}

    parent = get_parent_profile(user)
    if not parent:
        return {}

    children = list(get_parent_students(parent))

    current_student = (
        getattr(request, "_parent_current_student", None)
        or getattr(request, "parent_current_student", None)
        or getattr(request, "_parent_first_student", None)
        or get_first_parent_student(parent)
    )
    if current_student is None and children:
        current_student = children[0]

    counts = getattr(request, "_parent_nav_counts", None)
    if counts is None:
        counts = compute_parent_nav_counts(parent) or {}

    # --------------------------------------------------------
    # RAW / FALLBACK COUNTS
    # --------------------------------------------------------
    chat_unread = _to_int(counts.get("chat_unread", 0))
    academic_unread = _to_int(counts.get("academic_unread", 0))
    teacher_unread = _to_int(counts.get("teacher_unread", 0))
    challenge_unread = _to_int(counts.get("challenge_unread", 0))
    challenge_open = _to_int(counts.get("challenge_open", 0))
    forum_unread = _to_int(counts.get("forum_unread", 0))
    announcement_unread = _to_int(counts.get("announcement_unread", 0))
    notification_unread = _to_int(counts.get("notification_unread", 0))

    nav_message_count = _to_int(
        counts.get("messages", academic_unread + teacher_unread + chat_unread)
    )
    nav_challenge_count = _to_int(
        counts.get("challenges", challenge_open or challenge_unread)
    )
    nav_forum_count = _to_int(counts.get("forums", forum_unread))
    nav_announcement_count = _to_int(counts.get("announcements", announcement_unread))

    portal_unread = _to_int(
        counts.get(
            "portal_unread",
            notification_unread + challenge_unread + forum_unread + announcement_unread,
        )
    )

    total_unread = _to_int(
        counts.get(
            "total",
            nav_message_count + challenge_unread + forum_unread + announcement_unread + notification_unread,
        )
    )

    active_tab = _guess_active_tab(request)

    # --------------------------------------------------------
    # URLS
    # --------------------------------------------------------
    dashboard_url = safe_reverse("parents:dashboard") or "/"

    student_nav_url = (
        safe_reverse("parents:student-detail", student_id=current_student.id)
        if current_student
        else dashboard_url
    )
    messages_nav_url = (
        safe_reverse("parents:messages", student_id=current_student.id)
        if current_student
        else dashboard_url
    )
    thread_nav_url = (
        safe_reverse("parents:chat-home", student_id=current_student.id)
        if current_student
        else dashboard_url
    )
    challenge_nav_url = (
        safe_reverse("parents:challenge-home", student_id=current_student.id)
        if current_student
        else dashboard_url
    )

    forum_nav_url = safe_reverse("parents:forum-index") or dashboard_url
    announcement_nav_url = safe_reverse("parents:announcement-index") or dashboard_url
    notification_nav_url = safe_reverse("parents:notification-index") or dashboard_url

    school_chat_create_url = (
        safe_reverse("parents:school-chat-create", student_id=current_student.id)
        if current_student
        else dashboard_url
    )

    if current_student:
        parent_chat_create_url = (
            safe_reverse("parents:parent-chat-create", student_id=current_student.id)
            or dashboard_url
        )
    else:
        parent_chat_create_url = (
            safe_reverse("parents:parent-chat-create-global")
            or dashboard_url
        )

    challenge_create_url = (
        safe_reverse("parents:challenge-create", student_id=current_student.id)
        if current_student
        else dashboard_url
    )

    logout_url = (
        safe_reverse("logout")
        or safe_reverse("accounts:logout")
        or "/accounts/logout/"
    )

    # --------------------------------------------------------
    # WEBSOCKET URLS
    # Allow settings override if user wants to disable or change them
    # --------------------------------------------------------
    parent_notification_ws_url = _setting_path(
        "PARENTS_NOTIFICATION_WS_URL",
        "/ws/parents/notifications/",
        allow_blank=True,
    )
    parent_chat_ws_base_url = _setting_path(
        "PARENTS_CHAT_WS_BASE_URL",
        "/ws/parents/chat/",
        allow_blank=True,
    )

    # --------------------------------------------------------
    # TEMPLATE CONTEXT
    # --------------------------------------------------------
    return {
        # identities
        "parent_profile": parent,
        "parent": parent,

        # children / current student
        "parent_children": children,
        "parent_children_count": len(children),
        "has_parent_children": bool(children),
        "current_student": current_student,
        "current_student_id": getattr(current_student, "id", None),
        "current_student_name": student_display_name(current_student) if current_student else "",
        "current_student_initial": _student_initial(current_student),

        # active ui state
        "active_tab": active_tab,
        "mobile_title": _build_mobile_title(active_tab, current_student),
        "mobile_subtitle": _build_mobile_subtitle(active_tab),

        # top-level nav counts
        "nav_message_count": nav_message_count,
        "nav_challenge_count": nav_challenge_count,
        "nav_forum_count": nav_forum_count,
        "nav_announcement_count": nav_announcement_count,

        # badge semantics
        # notification_count = portal_unread so shell badge can reflect whole portal activity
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

        # canonical nav urls
        "parent_home_url": dashboard_url,
        "student_nav_url": student_nav_url,
        "messages_nav_url": messages_nav_url,
        "thread_nav_url": thread_nav_url,
        "chat_nav_url": thread_nav_url,
        "challenge_nav_url": challenge_nav_url,
        "forum_nav_url": forum_nav_url,
        "announcement_nav_url": announcement_nav_url,
        "notification_nav_url": notification_nav_url,

        # aliases used by older templates
        "parent_forum_url": forum_nav_url,
        "parent_announcement_index_url": announcement_nav_url,
        "parent_notification_index_url": notification_nav_url,
        "logout_url": logout_url,

        # create-entry urls
        "school_chat_create_url": school_chat_create_url,
        "parent_chat_create_url": parent_chat_create_url,
        "challenge_create_url": challenge_create_url,

        # websocket hooks
        "parent_notification_ws_url": parent_notification_ws_url,
        "parent_chat_ws_base_url": parent_chat_ws_base_url,
    }