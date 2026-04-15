from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from django.db.models import Count, Q
from django.db.models.functions import TruncDate
from django.utils import timezone

from .models import Album, Attachment, Category, Photo, Post

DEFAULT_ALBUM_NAME = "General"
DEFAULT_CATEGORY_NAME = "General"


@dataclass(frozen=True)
class DashboardPayload:
    kpi: dict[str, Any]
    recent_posts: Any
    recent_albums: Any
    recent_photos: Any
    posts_daily: dict[str, list[Any]]
    today: Any


def safe_delete_fieldfile(field_file) -> None:
    try:
        if field_file and getattr(field_file, "name", ""):
            field_file.delete(save=False)
    except Exception:
        return


def get_or_create_category(name: str | None):
    name = (name or "").strip()
    if not name:
        return None
    existing = Category.objects.filter(name__iexact=name).first()
    if existing:
        return existing
    return Category.objects.create(name=name)


def get_or_create_default_album():
    default_cat = get_or_create_category(DEFAULT_CATEGORY_NAME)
    album = Album.objects.filter(name__iexact=DEFAULT_ALBUM_NAME).first()
    if album:
        return album
    return Album.objects.create(
        name=DEFAULT_ALBUM_NAME,
        category=default_cat,
        is_public=True,
        featured=False,
        status=Album.Status.PUBLISHED,
    )


def resolve_post_status(raw: str | None) -> str:
    value = (raw or "").strip().upper()
    mapping = {
        "DRAFT": Post.Status.DRAFT,
        "D": Post.Status.DRAFT,
        Post.Status.DRAFT: Post.Status.DRAFT,
        "SCHEDULED": Post.Status.SCHEDULED,
        "SCHED": Post.Status.SCHEDULED,
        "SCHEDULE": Post.Status.SCHEDULED,
        Post.Status.SCHEDULED: Post.Status.SCHEDULED,
        "PUBLISHED": Post.Status.PUBLISHED,
        "PUBLISH": Post.Status.PUBLISHED,
        "PUB": Post.Status.PUBLISHED,
        Post.Status.PUBLISHED: Post.Status.PUBLISHED,
    }
    return mapping.get(value, value)


def normalize_publish_state(instance) -> None:
    if not getattr(instance, "publish_at", None):
        return
    now = timezone.now()
    if instance.status == Post.Status.PUBLISHED and instance.publish_at > now:
        instance.status = Post.Status.SCHEDULED
    elif instance.status == Post.Status.SCHEDULED and instance.publish_at <= now:
        instance.status = Post.Status.PUBLISHED


def build_dashboard_payload() -> DashboardPayload:
    now = timezone.now()
    start = (now - timedelta(days=13)).date()

    published_daily = (
        Post.objects.filter(status=Post.Status.PUBLISHED, publish_at__date__gte=start)
        .annotate(day=TruncDate("publish_at"))
        .values("day")
        .annotate(c=Count("id"))
        .order_by("day")
    )
    day_map = {row["day"]: row["c"] for row in published_daily}
    labels, counts = [], []
    for i in range(14):
        day = start + timedelta(days=i)
        labels.append(day.strftime("%b %d"))
        counts.append(day_map.get(day, 0))

    attachment_counts = Attachment.objects.values("kind").annotate(total=Count("id"))
    attachment_map = {row["kind"]: row["total"] for row in attachment_counts}

    kpi = {
        "total_posts": Post.objects.count(),
        "published": Post.objects.filter(status=Post.Status.PUBLISHED).count(),
        "scheduled": Post.objects.filter(status=Post.Status.SCHEDULED, publish_at__gt=now).count(),
        "drafts": Post.objects.filter(status=Post.Status.DRAFT).count(),
        "blog": Post.objects.filter(kind=Post.Kind.BLOG).count(),
        "announcements": Post.objects.filter(kind=Post.Kind.ANNOUNCEMENT).count(),
        "results": Post.objects.filter(kind=Post.Kind.RESULT).count(),
        "photos": Photo.objects.count(),
        "albums": Album.objects.count(),
        "attachments_total": Attachment.objects.count(),
        "attachments": {
            "image": attachment_map.get(Attachment.Kind.IMAGE, 0),
            "video": attachment_map.get(Attachment.Kind.VIDEO, 0),
            "document": attachment_map.get(Attachment.Kind.DOCUMENT, 0),
        },
    }

    recent_posts = Post.objects.select_related("category", "author").order_by("-updated", "-created")[:10]
    recent_albums = (
        Album.objects.select_related("category")
        .annotate(photo_count=Count("photos"))
        .order_by("-updated", "-created")[:8]
    )
    recent_photos = Photo.objects.select_related("album").order_by("-created")[:12]

    return DashboardPayload(
        kpi=kpi,
        recent_posts=recent_posts,
        recent_albums=recent_albums,
        recent_photos=recent_photos,
        posts_daily={"labels": labels, "counts": counts},
        today=timezone.localdate(),
    )


def public_post_queryset(kind_mode: str, q: str = "", category_slug: str = ""):
    qs = Post.objects.published().select_related("category", "author")
    if kind_mode == "updates":
        qs = qs.filter(kind__in=[Post.Kind.ANNOUNCEMENT, Post.Kind.RESULT])
    else:
        qs = qs.filter(kind=Post.Kind.BLOG)
    if category_slug:
        qs = qs.filter(category__slug=category_slug)
    if q:
        qs = qs.filter(
            Q(title__icontains=q)
            | Q(summary__icontains=q)
            | Q(body__icontains=q)
            | Q(category__name__icontains=q)
        )
    return qs.order_by("-pinned", "-publish_at", "-created")
