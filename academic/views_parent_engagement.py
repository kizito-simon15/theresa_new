from __future__ import annotations

from functools import wraps
from typing import Iterable, Optional

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Q
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from accounts.models import ParentUser
from apps.students.models import Student

from .forms import (
    AcademicForumForm,
    AcademicParentAnnouncementForm,
)

try:
    from .forms import AcademicForumTopicModerationForm
except Exception:  # pragma: no cover
    AcademicForumTopicModerationForm = None  # type: ignore

from .models import (
    AcademicParentAnnouncement,
    AcademicParentForum,
)

from parents.models import (
    ParentAnnouncement,
    ParentForum,
    ParentForumReply,
    ParentForumTopic,
)

from parents.services.academic_bridge import (
    sync_parent_announcement_from_academic,
    sync_parent_forum_from_academic,
)


# ============================================================
# AUTH / ACCESS HELPERS
# ============================================================

def _has_any_attr(user, names: Iterable[str]) -> bool:
    for name in names:
        try:
            value = getattr(user, name, None)
            if value is not None:
                return True
        except Exception:
            continue
    return False


def is_academic_user(user) -> bool:
    if not user or not getattr(user, "is_authenticated", False):
        return False

    if getattr(user, "is_superuser", False):
        return True

    if _has_any_attr(user, ["academicuser", "headteacheruser", "teacheruser", "secretaryuser"]):
        return True

    try:
        if user.groups.filter(
            name__in=["Academic", "Head Teacher", "Teachers", "Secretary"]
        ).exists():
            return True
    except Exception:
        pass

    # soft fallback kwa baadhi ya mifumo ya zamani
    if getattr(user, "is_staff", False):
        return True

    return False


def academic_required(view_func):
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if not is_academic_user(request.user):
            raise PermissionDenied("Academic access only.")
        return view_func(request, *args, **kwargs)

    return _wrapped


# ============================================================
# MODEL / FIELD HELPERS
# ============================================================

def _has_field(model, field_name: str) -> bool:
    try:
        model._meta.get_field(field_name)
        return True
    except Exception:
        return False


def _forum_has(field_name: str) -> bool:
    return _has_field(AcademicParentForum, field_name)


def _topic_has(field_name: str) -> bool:
    return _has_field(ParentForumTopic, field_name)


def _reply_has(field_name: str) -> bool:
    return _has_field(ParentForumReply, field_name)


def _announcement_has(field_name: str) -> bool:
    return _has_field(AcademicParentAnnouncement, field_name)


# ============================================================
# GENERIC HELPERS
# ============================================================

def safe_reverse(name: str, **kwargs) -> str:
    try:
        return reverse(name, kwargs=kwargs) if kwargs else reverse(name)
    except NoReverseMatch:
        return ""


def _trim(value) -> str:
    return (value or "").strip()


def _paginate(request: HttpRequest, queryset, per_page: int = 15):
    paginator = Paginator(queryset, per_page)
    return paginator.get_page(request.GET.get("page"))


def _safe_name(value, default: str = "—") -> str:
    if value is None:
        return default

    for attr in ("name", "title", "username"):
        text = getattr(value, attr, None)
        if text:
            return str(text).strip()

    first = getattr(value, "firstname", "") or getattr(value, "first_name", "")
    middle = getattr(value, "middle_name", "")
    last = getattr(value, "surname", "") or getattr(value, "last_name", "")
    full = " ".join([x for x in [first, middle, last] if x]).strip()

    return full or str(value).strip() or default


def _base_context(request: HttpRequest, page_title: str, page_subtitle: str = "") -> dict:
    return {
        "page_title": page_title,
        "page_subtitle": page_subtitle,
        "section": "parent_engagement",
        "active_section": "parent_engagement",
        "active_page": request.resolver_match.url_name if request.resolver_match else "",
        "parent_engagement_dashboard_url": safe_reverse("academic:parent-engagement-dashboard"),
        "parent_engagement_forums_url": safe_reverse("academic:parent-engagement-forums"),
        "parent_engagement_announcements_url": safe_reverse("academic:parent-engagement-announcements"),
        "parent_engagement_rules_url": safe_reverse("academic:parent-engagement-rules"),
        "now": timezone.now(),
    }


# ============================================================
# FORUM DISPLAY HELPERS
# ============================================================

def _forum_display_title(forum: AcademicParentForum) -> str:
    title = _trim(getattr(forum, "title", ""))
    if title:
        return title

    parts: list[str] = []

    student_class = getattr(forum, "student_class", None)
    subject = getattr(forum, "subject", None)

    if student_class:
        parts.append(_safe_name(student_class))
    if subject:
        parts.append(_safe_name(subject))

    if parts:
        return " • ".join(parts)

    return "Forum ya Wazazi"


def _forum_display_subtitle(forum: AcademicParentForum) -> str:
    bits: list[str] = []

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
    if getattr(forum, "moderated_by", None):
        bits.append(f"Moderator: {_safe_name(forum.moderated_by)}")

    return " • ".join(bits) if bits else "Forum ya wazazi kwa mjadala na ushirikiano."


def _safe_topic_title(topic: ParentForumTopic) -> str:
    if _topic_has("title"):
        title = _trim(getattr(topic, "title", ""))
        if title:
            return title

    body = _trim(getattr(topic, "body", ""))
    if body:
        return body[:80] + ("..." if len(body) > 80 else "")

    return f"Topic #{topic.pk}"


def _safe_topic_body(topic: ParentForumTopic) -> str:
    return _trim(getattr(topic, "body", ""))


def _safe_reply_body(reply: ParentForumReply) -> str:
    return _trim(getattr(reply, "body", ""))


def _topic_sort_order() -> list[str]:
    order: list[str] = []

    if _topic_has("is_pinned"):
        order.append("-is_pinned")
    elif _topic_has("pinned"):
        order.append("-pinned")

    if _topic_has("last_activity_at"):
        order.append("-last_activity_at")
    elif _topic_has("updated_at"):
        order.append("-updated_at")
    elif _topic_has("created_at"):
        order.append("-created_at")

    order.append("-id")
    return order


def _reply_sort_order() -> list[str]:
    order: list[str] = []

    if _reply_has("created_at"):
        order.append("created_at")

    order.append("id")
    return order


# ============================================================
# RUNTIME BRIDGE HELPERS
# ============================================================

def _runtime_forum_for_academic(forum: AcademicParentForum) -> Optional[ParentForum]:
    runtime_forum = getattr(forum, "runtime_forum", None)
    if runtime_forum is not None:
        return runtime_forum

    try:
        return ParentForum.objects.filter(academic_forum=forum).first()
    except Exception:
        return None


def _forum_topics_qs_for_academic_forum(forum: AcademicParentForum):
    runtime_forum = _runtime_forum_for_academic(forum)
    if runtime_forum is None:
        return ParentForumTopic.objects.none()

    qs = ParentForumTopic.objects.filter(
        forum=runtime_forum,
        is_deleted=False,
    ).select_related(
        "forum",
        "forum__academic_forum",
        "created_by_parent",
        "created_by",
    )

    if _topic_has("is_active"):
        qs = qs.filter(is_active=True)

    if _topic_has("is_hidden"):
        qs = qs.filter(is_hidden=False)

    return qs


def _recent_topics_qs():
    qs = ParentForumTopic.objects.filter(
        is_deleted=False,
        forum__academic_forum__isnull=False,
    ).select_related(
        "forum",
        "forum__academic_forum",
        "created_by_parent",
        "created_by",
    )

    if _topic_has("is_active"):
        qs = qs.filter(is_active=True)

    if _topic_has("is_hidden"):
        qs = qs.filter(is_hidden=False)

    return qs.order_by(*_topic_sort_order())


# ============================================================
# FORUM COUNT HELPERS
# ============================================================

def _attach_topics_count_to_forums(forums) -> list[AcademicParentForum]:
    forums = list(forums)
    if not forums:
        return forums

    forum_ids = [item.pk for item in forums if getattr(item, "pk", None)]
    runtime_map: dict[int, int] = {}
    counts_map: dict[int, int] = {}

    try:
        runtime_rows = ParentForum.objects.filter(
            academic_forum_id__in=forum_ids
        ).values_list("academic_forum_id", "id")
        runtime_map = {academic_id: runtime_id for academic_id, runtime_id in runtime_rows}
    except Exception:
        runtime_map = {}

    if runtime_map:
        try:
            raw_counts = (
                ParentForumTopic.objects.filter(
                    forum_id__in=list(runtime_map.values()),
                    is_deleted=False,
                )
                .values_list("forum_id")
                .annotate(total=Count("id"))
            )
            runtime_counts = {runtime_id: total for runtime_id, total in raw_counts}
            counts_map = {
                academic_id: runtime_counts.get(runtime_id, 0) or 0
                for academic_id, runtime_id in runtime_map.items()
            }
        except Exception:
            counts_map = {}

    for forum in forums:
        current = getattr(forum, "topics_count", None)
        if current is None:
            setattr(forum, "topics_count", counts_map.get(forum.pk, 0) or 0)
        else:
            try:
                setattr(forum, "topics_count", int(current or 0))
            except Exception:
                setattr(forum, "topics_count", counts_map.get(forum.pk, 0) or 0)

        setattr(forum, "runtime_forum_obj", _runtime_forum_for_academic(forum))

    return forums


def _forum_stats(forums_on_page) -> dict:
    forums_on_page = list(forums_on_page)
    total_forums = len(forums_on_page)
    active_forums = sum(1 for item in forums_on_page if getattr(item, "is_active", False))
    total_topics = sum(int(getattr(item, "topics_count", 0) or 0) for item in forums_on_page)
    moderators_count = sum(1 for item in forums_on_page if getattr(item, "moderated_by", None))
    return {
        "forums_on_page_count": total_forums,
        "active_forums_on_page": active_forums,
        "total_topics_on_page": total_topics,
        "moderated_forums_on_page": moderators_count,
    }


# ============================================================
# PARENT TARGET HELPERS FOR ANNOUNCEMENTS
# ============================================================

def _student_parent_ids(student: Student) -> set[int]:
    parent_ids: set[int] = set()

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


def _announcement_target_parents(announcement: AcademicParentAnnouncement) -> list[ParentUser]:
    scope = getattr(announcement, "scope_type", "")

    if scope == "all_parents":
        return list(ParentUser.objects.all().order_by("id"))

    if scope == "class":
        return _parents_for_class(getattr(announcement, "student_class", None))

    if scope == "subject_class":
        return _parents_for_class(getattr(announcement, "student_class", None))

    if scope == "single_student_parent":
        return _parents_for_single_student(getattr(announcement, "student", None))

    if scope == "single_parent" and getattr(announcement, "target_parent_id", None):
        return [announcement.target_parent]

    return []


# ============================================================
# FORM SAVE HELPERS
# ============================================================

def _save_academic_forum_form(form: AcademicForumForm, user):
    try:
        return form.save(created_by=user)
    except TypeError:
        obj = form.save(commit=False)
        if hasattr(obj, "created_by") and not getattr(obj, "created_by_id", None):
            obj.created_by = user
        obj.save()
        if hasattr(form, "save_m2m"):
            form.save_m2m()
        return obj


def _save_academic_announcement_form(form: AcademicParentAnnouncementForm, user):
    try:
        return form.save(posted_by=user)
    except TypeError:
        obj = form.save(commit=False)
        if hasattr(obj, "posted_by") and not getattr(obj, "posted_by_id", None):
            obj.posted_by = user
        obj.save()
        if hasattr(form, "save_m2m"):
            form.save_m2m()
        return obj


# ============================================================
# DASHBOARD
# ============================================================

@login_required
@academic_required
def parent_engagement_dashboard(request: HttpRequest) -> HttpResponse:
    forums = AcademicParentForum.objects.all()

    replies = ParentForumReply.objects.filter(
        is_deleted=False,
        topic__forum__academic_forum__isnull=False,
    )
    if _reply_has("is_hidden"):
        replies = replies.filter(is_hidden=False)

    announcements = AcademicParentAnnouncement.objects.all()

    context = {
        **_base_context(
            request,
            "Parent Engagement Dashboard",
            "Overview ya forums, topics, replies na announcements za wazazi.",
        ),
        "forums_count": forums.count(),
        "topics_count": _recent_topics_qs().count(),
        "replies_count": replies.count(),
        "announcements_count": announcements.count(),
        "recent_topics": _recent_topics_qs()[:8],
        "recent_announcements": announcements.order_by("-publish_from", "-id")[:8],
    }
    return render(request, "academic/parent_engagement/dashboard.html", context)


# ============================================================
# FORUM MANAGEMENT
# ============================================================

@login_required
@academic_required
def forum_list(request: HttpRequest) -> HttpResponse:
    q = _trim(request.GET.get("q"))
    active = _trim(request.GET.get("active")).lower()

    qs = AcademicParentForum.objects.select_related(
        "student_class",
        "subject",
        "session",
        "term",
        "exam_window",
        "moderated_by",
        "created_by",
    )

    if q:
        filters = Q(title__icontains=q) | Q(description__icontains=q)
        if _forum_has("student_class"):
            filters |= Q(student_class__name__icontains=q)
        if _forum_has("subject"):
            filters |= Q(subject__name__icontains=q)
        qs = qs.filter(filters)

    if active == "yes":
        qs = qs.filter(is_active=True)
    elif active == "no":
        qs = qs.filter(is_active=False)

    qs = qs.order_by("student_class__name", "subject__name", "-id")

    page_obj = _paginate(request, qs, per_page=15)
    forums = _attach_topics_count_to_forums(page_obj.object_list)
    stats = _forum_stats(forums)

    context = {
        **_base_context(request, "Forum Management", "Tengeneza na simamia forums za wazazi."),
        "page_obj": page_obj,
        "forums": forums,
        "q": q,
        "active": active,
        "create_url": reverse("academic:parent-engagement-forum-create"),
        **stats,
    }
    return render(request, "academic/parent_engagement/forum_list.html", context)


@login_required
@academic_required
def forum_create(request: HttpRequest) -> HttpResponse:
    if request.method == "POST":
        form = AcademicForumForm(request.POST, request.FILES)
        if form.is_valid():
            with transaction.atomic():
                forum = _save_academic_forum_form(form, request.user)
                sync_parent_forum_from_academic(forum)

            messages.success(request, "Forum imetengenezwa vizuri na imesynciwa portal ya wazazi.")
            return redirect("academic:parent-engagement-forum-detail", forum_id=forum.id)

        messages.error(request, "Tafadhali sahihisha makosa kwenye fomu.")
    else:
        form = AcademicForumForm()

    context = {
        **_base_context(
            request,
            "Create Forum",
            "Sanidi forum ambayo wazazi wataitumia kwa mjadala, maoni na ushirikiano.",
        ),
        "form": form,
        "forum": None,
        "back_url": reverse("academic:parent-engagement-forums"),
    }
    return render(request, "academic/parent_engagement/forum_form.html", context)


@login_required
@academic_required
def forum_update(request: HttpRequest, forum_id: int) -> HttpResponse:
    forum = get_object_or_404(
        AcademicParentForum.objects.select_related(
            "student_class",
            "subject",
            "session",
            "term",
            "exam_window",
            "moderated_by",
            "created_by",
        ),
        pk=forum_id,
    )

    if request.method == "POST":
        form = AcademicForumForm(request.POST, request.FILES, instance=forum)
        if form.is_valid():
            with transaction.atomic():
                forum = _save_academic_forum_form(form, request.user)
                sync_parent_forum_from_academic(forum)

            messages.success(request, "Forum imeboreshwa vizuri na runtime forum imesynciwa.")
            return redirect("academic:parent-engagement-forum-detail", forum_id=forum.id)

        messages.error(request, "Tafadhali sahihisha makosa kwenye fomu.")
    else:
        form = AcademicForumForm(instance=forum)

    context = {
        **_base_context(request, "Update Forum", "Badilisha taarifa za forum ya wazazi."),
        "forum": forum,
        "forum_title": _forum_display_title(forum),
        "form": form,
        "back_url": reverse("academic:parent-engagement-forum-detail", kwargs={"forum_id": forum.id}),
    }
    return render(request, "academic/parent_engagement/forum_form.html", context)


@login_required
@academic_required
def forum_detail(request: HttpRequest, forum_id: int) -> HttpResponse:
    forum = get_object_or_404(
        AcademicParentForum.objects.select_related(
            "student_class",
            "subject",
            "session",
            "term",
            "exam_window",
            "moderated_by",
            "created_by",
        ),
        pk=forum_id,
    )

    runtime_forum = _runtime_forum_for_academic(forum)
    topics = _forum_topics_qs_for_academic_forum(forum)

    try:
        topics = topics.annotate(replies_count=Count("replies", distinct=True))
    except Exception:
        pass

    topics = topics.order_by(*_topic_sort_order())
    page_obj = _paginate(request, topics, per_page=15)

    context = {
        **_base_context(request, _forum_display_title(forum), _forum_display_subtitle(forum)),
        "forum": forum,
        "runtime_forum": runtime_forum,
        "forum_title": _forum_display_title(forum),
        "forum_subtitle": _forum_display_subtitle(forum),
        "topics": page_obj.object_list,
        "page_obj": page_obj,
        "topics_total": page_obj.paginator.count,
        "edit_url": reverse("academic:parent-engagement-forum-update", kwargs={"forum_id": forum.id}),
        "back_url": reverse("academic:parent-engagement-forums"),
    }
    return render(request, "academic/parent_engagement/forum_detail.html", context)


# ============================================================
# TOPIC / REPLY MODERATION
# ============================================================

@login_required
@academic_required
def forum_topic_detail(request: HttpRequest, topic_id: int) -> HttpResponse:
    topics_qs = ParentForumTopic.objects.filter(
        is_deleted=False,
        forum__academic_forum__isnull=False,
    ).select_related(
        "forum",
        "forum__academic_forum",
        "created_by_parent",
        "created_by",
    )

    if _topic_has("is_active"):
        topics_qs = topics_qs.filter(is_active=True)

    if _topic_has("is_hidden"):
        topics_qs = topics_qs.filter(is_hidden=False)

    topic = get_object_or_404(topics_qs, pk=topic_id)

    replies = ParentForumReply.objects.filter(
        topic=topic,
        is_deleted=False,
    ).select_related(
        "sender_parent",
        "sender",
    )

    if _reply_has("is_hidden"):
        replies = replies.filter(is_hidden=False)

    replies = replies.order_by(*_reply_sort_order())

    moderation_form = None
    if AcademicForumTopicModerationForm is not None:
        try:
            moderation_form = AcademicForumTopicModerationForm(instance=topic)
        except Exception:
            moderation_form = None

    academic_forum = getattr(getattr(topic, "forum", None), "academic_forum", None)

    context = {
        **_base_context(request, _safe_topic_title(topic), "Soma topic na simamia replies zake."),
        "topic": topic,
        "topic_title": _safe_topic_title(topic),
        "topic_body": _safe_topic_body(topic),
        "forum": getattr(topic, "forum", None),
        "academic_forum": academic_forum,
        "replies": replies,
        "moderation_form": moderation_form,
        "moderate_url": reverse("academic:parent-engagement-topic-moderate", kwargs={"topic_id": topic.id}),
        "back_url": (
            reverse("academic:parent-engagement-forum-detail", kwargs={"forum_id": academic_forum.id})
            if academic_forum is not None
            else reverse("academic:parent-engagement-forums")
        ),
    }
    return render(request, "academic/parent_engagement/topic_detail.html", context)


@login_required
@academic_required
def forum_topic_moderate(request: HttpRequest, topic_id: int) -> HttpResponse:
    topic = get_object_or_404(
        ParentForumTopic.objects.filter(is_deleted=False, forum__academic_forum__isnull=False),
        pk=topic_id,
    )

    if request.method != "POST":
        raise Http404()

    if AcademicForumTopicModerationForm is not None:
        form = AcademicForumTopicModerationForm(request.POST, instance=topic)
        if form.is_valid():
            form.save()
            messages.success(request, "Topic moderation imehifadhiwa.")
        else:
            messages.error(request, "Tafadhali sahihisha makosa kwenye moderation form.")
        return redirect("academic:parent-engagement-topic-detail", topic_id=topic.id)

    changed = False

    if _topic_has("is_active") and "is_active" in request.POST:
        topic.is_active = request.POST.get("is_active") in {"1", "true", "True", "on", "yes"}
        changed = True

    if _topic_has("is_hidden") and "is_hidden" in request.POST:
        topic.is_hidden = request.POST.get("is_hidden") in {"1", "true", "True", "on", "yes"}
        changed = True

    if _topic_has("is_pinned") and "is_pinned" in request.POST:
        topic.is_pinned = request.POST.get("is_pinned") in {"1", "true", "True", "on", "yes"}
        changed = True
    elif _topic_has("pinned") and "pinned" in request.POST:
        topic.pinned = request.POST.get("pinned") in {"1", "true", "True", "on", "yes"}
        changed = True

    if changed:
        topic.save()
        messages.success(request, "Topic moderation imehifadhiwa.")
    else:
        messages.info(request, "Hakuna field ya moderation iliyopatikana ya kubadilisha.")

    return redirect("academic:parent-engagement-topic-detail", topic_id=topic.id)


@login_required
@academic_required
def forum_reply_moderate(request: HttpRequest, reply_id: int) -> HttpResponse:
    reply = get_object_or_404(
        ParentForumReply.objects.select_related("topic", "topic__forum", "topic__forum__academic_forum"),
        pk=reply_id,
        is_deleted=False,
        topic__forum__academic_forum__isnull=False,
    )

    if request.method != "POST":
        raise Http404()

    action = _trim(request.POST.get("action")).lower()

    if action == "hide" and _reply_has("is_hidden"):
        reply.is_hidden = True
        reply.save()
        messages.success(request, "Reply imefichwa.")
    elif action == "show" and _reply_has("is_hidden"):
        reply.is_hidden = False
        reply.save()
        messages.success(request, "Reply imeonyeshwa tena.")
    elif action == "delete" and _reply_has("is_deleted"):
        reply.is_deleted = True
        reply.save()
        messages.success(request, "Reply imeondolewa.")
    else:
        messages.error(request, "Action haijatambulika au field haipo kwenye model.")

    return redirect("academic:parent-engagement-topic-detail", topic_id=reply.topic_id)


# ============================================================
# ANNOUNCEMENT MANAGEMENT
# ============================================================

@login_required
@academic_required
def announcement_list(request: HttpRequest) -> HttpResponse:
    q = _trim(request.GET.get("q"))
    active = _trim(request.GET.get("active")).lower()

    qs = AcademicParentAnnouncement.objects.select_related(
        "student_class",
        "subject",
        "student",
        "target_parent",
        "posted_by",
        "session",
        "term",
        "exam",
        "exam_window",
    ).order_by("-publish_from", "-id")

    if q:
        filters = Q(title__icontains=q) | Q(body__icontains=q)

        if _announcement_has("student_class"):
            filters |= Q(student_class__name__icontains=q)

        if _announcement_has("subject"):
            filters |= Q(subject__name__icontains=q)

        if _announcement_has("student"):
            try:
                filters |= (
                    Q(student__firstname__icontains=q)
                    | Q(student__first_name__icontains=q)
                    | Q(student__surname__icontains=q)
                    | Q(student__last_name__icontains=q)
                    | Q(student__registration_number__icontains=q)
                )
            except Exception:
                pass

        if _announcement_has("target_parent"):
            try:
                filters |= Q(target_parent__username__icontains=q)
            except Exception:
                pass

        qs = qs.filter(filters)

    if active == "yes":
        qs = qs.filter(is_active=True)
    elif active == "no":
        qs = qs.filter(is_active=False)

    page_obj = _paginate(request, qs, per_page=15)
    announcements = list(page_obj.object_list)

    for item in announcements:
        try:
            item.recipients_count = len(_announcement_target_parents(item))
        except Exception:
            item.recipients_count = 0

        try:
            runtime_announcement = getattr(item, "runtime_announcement", None)
            item.synced_recipients_count = runtime_announcement.recipients.count() if runtime_announcement else 0
        except Exception:
            item.synced_recipients_count = 0

    active_announcements_on_page = sum(
        1 for item in announcements if getattr(item, "is_active", False)
    )

    total_recipients_on_page = sum(
        int(getattr(item, "recipients_count", 0) or 0)
        for item in announcements
    )

    context = {
        **_base_context(
            request,
            "Parent Announcements",
            "Tengeneza na simamia matangazo ya wazazi.",
        ),
        "announcements": announcements,
        "page_obj": page_obj,
        "q": q,
        "active": active,
        "create_url": reverse("academic:parent-engagement-announcement-create"),
        "active_announcements_on_page": active_announcements_on_page,
        "total_recipients_on_page": total_recipients_on_page,
    }
    return render(
        request,
        "academic/parent_engagement/announcement_list.html",
        context,
    )


@login_required
@academic_required
def announcement_create(request: HttpRequest) -> HttpResponse:
    if request.method == "POST":
        form = AcademicParentAnnouncementForm(request.POST, request.FILES)
        if form.is_valid():
            with transaction.atomic():
                announcement = _save_academic_announcement_form(form, request.user)
                sync_parent_announcement_from_academic(announcement)

            messages.success(request, "Tangazo limeundwa vizuri na limesynciwa portal ya wazazi.")
            return redirect(
                "academic:parent-engagement-announcement-detail",
                announcement_id=announcement.id,
            )

        messages.error(request, "Tafadhali sahihisha makosa kwenye fomu ya tangazo.")
    else:
        initial = {}
        if _announcement_has("publish_from"):
            initial["publish_from"] = timezone.localtime().replace(second=0, microsecond=0)
        if _announcement_has("is_active"):
            initial["is_active"] = True

        form = AcademicParentAnnouncementForm(initial=initial)

    context = {
        **_base_context(
            request,
            "Create Announcement",
            "Tengeneza tangazo litakaloonekana kwa wazazi.",
        ),
        "form": form,
        "back_url": reverse("academic:parent-engagement-announcements"),
    }
    return render(request, "academic/parent_engagement/announcement_form.html", context)


@login_required
@academic_required
def announcement_detail(request: HttpRequest, announcement_id: int) -> HttpResponse:
    announcement = get_object_or_404(
        AcademicParentAnnouncement.objects.select_related(
            "student_class",
            "subject",
            "student",
            "target_parent",
            "posted_by",
            "session",
            "term",
            "exam",
            "exam_window",
        ),
        pk=announcement_id,
    )

    recipients = _announcement_target_parents(announcement)
    runtime_announcement = getattr(announcement, "runtime_announcement", None)

    synced_recipients = []
    synced_recipients_count = 0

    if runtime_announcement is not None:
        try:
            synced_recipients = list(
                runtime_announcement.recipients.select_related("parent").order_by("-delivered_at", "-id")
            )
            synced_recipients_count = len(synced_recipients)
        except Exception:
            synced_recipients = []
            synced_recipients_count = 0

    context = {
        **_base_context(
            request,
            getattr(announcement, "title", "Announcement"),
            "Angalia details za tangazo na walengwa wake.",
        ),
        "announcement": announcement,
        "runtime_announcement": runtime_announcement,
        "recipients": recipients,
        "recipients_count": len(recipients),
        "synced_recipients": synced_recipients,
        "synced_recipients_count": synced_recipients_count,
        "back_url": reverse("academic:parent-engagement-announcements"),
    }
    return render(request, "academic/parent_engagement/announcement_detail.html", context)


@login_required
@academic_required
def announcement_sync_recipients(request: HttpRequest, announcement_id: int) -> HttpResponse:
    announcement = get_object_or_404(AcademicParentAnnouncement, pk=announcement_id)

    if request.method != "POST":
        raise Http404()

    runtime_announcement = sync_parent_announcement_from_academic(announcement)
    recipients_count = runtime_announcement.recipients.count()

    messages.success(
        request,
        f"Tangazo limesynciwa portal ya wazazi. Walengwa {recipients_count} wamehifadhiwa.",
    )
    return redirect(
        "academic:parent-engagement-announcement-detail",
        announcement_id=announcement.id,
    )