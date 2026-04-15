from __future__ import annotations

import uuid
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.storage import default_storage
from django.db import models
from django.db.models.signals import post_delete, post_save, pre_save
from django.dispatch import receiver
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify

User = get_user_model()


# =========================================================
# Upload + validation helpers
# =========================================================
ALLOWED_IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
ALLOWED_VIDEO_EXT = {".mp4", ".mov", ".m4v", ".avi", ".webm"}
ALLOWED_DOC_EXT = {".pdf"}
MAX_FILE_MB = 300


def _file_ext(name: str | None) -> str:
    return Path(name or "").suffix.lower()


def _upload_bucket(instance) -> str:
    model_name = instance.__class__.__name__.lower()
    return {
        "attachment": "attachments",
        "photo": "photos",
        "post": "covers",
        "album": "albums",
    }.get(model_name, "misc")


def upload_to(instance, filename: str) -> str:
    ext = _file_ext(filename)
    stem = slugify(Path(filename).stem)[:50] or instance.__class__.__name__.lower()
    token = uuid.uuid4().hex[:12]
    folder = timezone.now().strftime("%Y/%m")
    return f"victory/{_upload_bucket(instance)}/{folder}/{stem}-{token}{ext}"


def _validate_size(file) -> None:
    size_mb = (getattr(file, "size", 0) or 0) / (1024 * 1024)
    if size_mb > MAX_FILE_MB:
        raise ValidationError(f"File too large: {size_mb:.1f}MB > {MAX_FILE_MB}MB")


def validate_image_file(file) -> None:
    _validate_size(file)
    ext = _file_ext(getattr(file, "name", ""))
    if ext not in ALLOWED_IMAGE_EXT:
        allowed = ", ".join(sorted(ext.lstrip(".") for ext in ALLOWED_IMAGE_EXT))
        raise ValidationError(f"Unsupported image type. Allowed: {allowed}.")


def validate_attachment_file(file) -> None:
    _validate_size(file)
    ext = _file_ext(getattr(file, "name", ""))
    allowed = ALLOWED_IMAGE_EXT | ALLOWED_VIDEO_EXT | ALLOWED_DOC_EXT
    if ext not in allowed:
        raise ValidationError(
            "Unsupported file type. Allowed: images (jpg, jpeg, png, webp, gif), "
            "videos (mp4, mov, m4v, avi, webm), and pdf."
        )


def _delete_storage_file(file_name: str | None) -> None:
    if not file_name:
        return
    try:
        if default_storage.exists(file_name):
            default_storage.delete(file_name)
    except Exception:
        # Intentionally fail-soft for storage cleanup.
        return


def _unique_slug(model, text, instance=None, max_len: int = 48, field: str = "slug") -> str:
    base = slugify(text)[:max_len] or "item"
    slug = base
    qs = model.objects.all()
    if instance and instance.pk:
        qs = qs.exclude(pk=instance.pk)

    n = 1
    while qs.filter(**{field: slug}).exists():
        n += 1
        suffix = f"-{n}"
        slug = f"{base[: max_len - len(suffix)]}{suffix}"
    return slug


def normalize_publish_state(instance) -> None:
    status_enum = getattr(instance.__class__, "Status", None)
    if not status_enum or not getattr(instance, "publish_at", None):
        return

    now = timezone.now()
    if instance.status == status_enum.PUBLISHED and instance.publish_at > now:
        instance.status = status_enum.SCHEDULED
    elif instance.status == status_enum.SCHEDULED and instance.publish_at <= now:
        instance.status = status_enum.PUBLISHED


def _track_replaced_files(instance, field_names: tuple[str, ...]) -> None:
    if not getattr(instance, "pk", None):
        return

    try:
        old_instance = instance.__class__.objects.get(pk=instance.pk)
    except instance.__class__.DoesNotExist:
        return

    cleanup_names: list[str] = []
    replaced_map: dict[str, str] = {}

    for field_name in field_names:
        old_file = getattr(old_instance, field_name, None)
        new_file = getattr(instance, field_name, None)
        old_name = getattr(old_file, "name", "") if old_file else ""
        new_name = getattr(new_file, "name", "") if new_file else ""
        if old_name and old_name != new_name:
            cleanup_names.append(old_name)
            replaced_map[field_name] = old_name

    if cleanup_names:
        instance._cleanup_old_files = cleanup_names
    if replaced_map:
        instance._replaced_file_map = replaced_map


# =========================================================
# QuerySets
# =========================================================
class PostQuerySet(models.QuerySet):
    def published(self):
        now = timezone.now()
        return self.filter(status=Post.Status.PUBLISHED, publish_at__lte=now, is_public=True)

    def announcements(self):
        return self.published().filter(kind=Post.Kind.ANNOUNCEMENT)

    def blog(self):
        return self.published().filter(kind=Post.Kind.BLOG)

    def results(self):
        return self.published().filter(kind=Post.Kind.RESULT)

    def updates(self):
        return self.published().filter(kind__in=[Post.Kind.ANNOUNCEMENT, Post.Kind.RESULT])


class AlbumQuerySet(models.QuerySet):
    def public(self):
        return self.filter(is_public=True)

    def published(self):
        now = timezone.now()
        return self.filter(is_public=True, status=Album.Status.PUBLISHED, publish_at__lte=now)


class PhotoQuerySet(models.QuerySet):
    def public(self):
        return self.filter(is_public=True)


# =========================================================
# Models
# =========================================================
class Category(models.Model):
    name = models.CharField(max_length=100, unique=True)
    slug = models.SlugField(max_length=120, unique=True, blank=True)

    class Meta:
        ordering = ("name",)
        verbose_name_plural = "categories"

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = _unique_slug(Category, self.name, instance=self, max_len=60)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class Post(models.Model):
    class Kind(models.TextChoices):
        BLOG = "BLOG", "Blog"
        ANNOUNCEMENT = "ANN", "Announcement"
        RESULT = "RES", "Results"

    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Draft"
        SCHEDULED = "SCHED", "Scheduled"
        PUBLISHED = "PUB", "Published"

    author = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="content_posts",
    )
    category = models.ForeignKey(
        Category,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="posts",
    )

    title = models.CharField(max_length=180)
    slug = models.SlugField(max_length=200, unique=True, blank=True)
    kind = models.CharField(max_length=4, choices=Kind.choices, default=Kind.BLOG, db_index=True)

    status = models.CharField(max_length=6, choices=Status.choices, default=Status.DRAFT, db_index=True)
    publish_at = models.DateTimeField(default=timezone.now, db_index=True)

    pinned = models.BooleanField(default=False, db_index=True)
    is_public = models.BooleanField(default=True, db_index=True)

    summary = models.CharField(max_length=280, blank=True)
    body = models.TextField(blank=True)
    cover = models.ImageField(upload_to=upload_to, validators=[validate_image_file], blank=True, null=True)

    video_url = models.URLField(blank=True, help_text="Optional YouTube/Vimeo URL")
    created = models.DateTimeField(auto_now_add=True, db_index=True)
    updated = models.DateTimeField(auto_now=True, db_index=True)

    objects = PostQuerySet.as_manager()

    class Meta:
        ordering = ("-pinned", "-publish_at", "-created")
        indexes = [
            models.Index(fields=["kind", "status", "is_public"]),
            models.Index(fields=["-pinned", "-publish_at"]),
        ]

    def save(self, *args, **kwargs):
        _track_replaced_files(self, ("cover",))
        if not self.slug:
            self.slug = _unique_slug(Post, self.title, instance=self, max_len=90, field="slug")
        normalize_publish_state(self)
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse("content:post_detail", kwargs={"slug": self.slug})

    @property
    def is_published_now(self) -> bool:
        return bool(self.is_public and self.status == self.Status.PUBLISHED and self.publish_at <= timezone.now())

    def __str__(self):
        return self.title


class Attachment(models.Model):
    class Kind(models.TextChoices):
        IMAGE = "IMG", "Image"
        VIDEO = "VID", "Video"
        DOCUMENT = "DOC", "Document"

    post = models.ForeignKey(Post, related_name="attachments", on_delete=models.CASCADE)
    file = models.FileField(upload_to=upload_to, validators=[validate_attachment_file])
    caption = models.CharField(max_length=180, blank=True)
    kind = models.CharField(max_length=3, choices=Kind.choices, editable=False, default=Kind.DOCUMENT, db_index=True)
    created = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ("created", "pk")

    def clean(self):
        if self.file:
            validate_attachment_file(self.file)

    def save(self, *args, **kwargs):
        _track_replaced_files(self, ("file",))
        ext = _file_ext(getattr(self.file, "name", ""))
        if ext in ALLOWED_IMAGE_EXT:
            self.kind = Attachment.Kind.IMAGE
        elif ext in ALLOWED_VIDEO_EXT:
            self.kind = Attachment.Kind.VIDEO
        else:
            self.kind = Attachment.Kind.DOCUMENT
        super().save(*args, **kwargs)

    def __str__(self):
        name = Path(getattr(self.file, "name", "") or "file").name
        return f"{self.get_kind_display()}: {name}"


class Album(models.Model):
    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Draft"
        SCHEDULED = "SCHED", "Scheduled"
        PUBLISHED = "PUB", "Published"

    name = models.CharField(max_length=120)
    slug = models.SlugField(max_length=140, unique=True, blank=True)
    cover = models.ImageField(upload_to=upload_to, validators=[validate_image_file], blank=True, null=True)

    description = models.TextField(blank=True)
    featured = models.BooleanField(default=False, db_index=True)
    is_graduations = models.BooleanField(default=False, db_index=True)
    is_public = models.BooleanField(default=True, db_index=True)

    status = models.CharField(max_length=6, choices=Status.choices, default=Status.DRAFT, db_index=True)
    publish_at = models.DateTimeField(default=timezone.now, db_index=True)

    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="content_albums",
    )
    category = models.ForeignKey(
        Category,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="albums",
    )

    created = models.DateTimeField(auto_now_add=True, db_index=True)
    updated = models.DateTimeField(auto_now=True, db_index=True)

    objects = AlbumQuerySet.as_manager()

    class Meta:
        ordering = ("-featured", "-publish_at", "-created")
        indexes = [
            models.Index(fields=["status", "is_public"]),
            models.Index(fields=["-featured", "-publish_at"]),
        ]

    def save(self, *args, **kwargs):
        _track_replaced_files(self, ("cover",))
        if not self.slug:
            self.slug = _unique_slug(Album, self.name, instance=self, max_len=80)
        normalize_publish_state(self)
        super().save(*args, **kwargs)

    @property
    def effective_cover(self):
        if self.cover:
            return self.cover
        replacement = self.photos.order_by("-featured", "-created", "-pk").first()
        return getattr(replacement, "image", None)

    @property
    def is_published_now(self) -> bool:
        return bool(self.is_public and self.status == self.Status.PUBLISHED and self.publish_at <= timezone.now())

    def __str__(self):
        return self.name


class Photo(models.Model):
    album = models.ForeignKey(Album, related_name="photos", on_delete=models.CASCADE)
    image = models.ImageField(upload_to=upload_to, validators=[validate_image_file])
    caption = models.CharField(max_length=160, blank=True)

    is_public = models.BooleanField(default=True, db_index=True)
    featured = models.BooleanField(default=False, db_index=True)

    created = models.DateTimeField(auto_now_add=True, db_index=True)

    objects = PhotoQuerySet.as_manager()

    class Meta:
        ordering = ("-featured", "-created", "-pk")
        indexes = [models.Index(fields=["album", "is_public", "-created"])]

    def clean(self):
        if self.image:
            validate_image_file(self.image)

    def save(self, *args, **kwargs):
        _track_replaced_files(self, ("image",))
        super().save(*args, **kwargs)

    def __str__(self):
        return self.caption or f"Photo in {self.album}"


# =========================================================
# File lifecycle signals
# =========================================================
TRACKED_FILE_FIELDS: dict[type[models.Model], tuple[str, ...]] = {
    Post: ("cover",),
    Attachment: ("file",),
    Album: ("cover",),
    Photo: ("image",),
}


@receiver(pre_save, sender=Post)
@receiver(pre_save, sender=Attachment)
@receiver(pre_save, sender=Album)
@receiver(pre_save, sender=Photo)
def collect_replaced_files(sender, instance, **kwargs):
    _track_replaced_files(instance, TRACKED_FILE_FIELDS.get(sender, ()))


@receiver(post_save, sender=Post)
@receiver(post_save, sender=Attachment)
@receiver(post_save, sender=Album)
@receiver(post_save, sender=Photo)
def delete_replaced_files(sender, instance, **kwargs):
    for old_name in getattr(instance, "_cleanup_old_files", []):
        _delete_storage_file(old_name)
    if hasattr(instance, "_cleanup_old_files"):
        delattr(instance, "_cleanup_old_files")


@receiver(post_save, sender=Photo)
def keep_album_cover_synced_on_photo_replace(sender, instance, created, **kwargs):
    old_name = getattr(instance, "_replaced_file_map", {}).get("image")
    if not old_name or not instance.album_id or not getattr(instance.image, "name", ""):
        return

    album = instance.album
    current_cover_name = getattr(getattr(album, "cover", None), "name", "")
    if current_cover_name == old_name:
        album.cover = instance.image.name
        album.save(update_fields=["cover", "updated"])


@receiver(post_delete, sender=Post)
@receiver(post_delete, sender=Attachment)
@receiver(post_delete, sender=Album)
@receiver(post_delete, sender=Photo)
def delete_current_files_on_delete(sender, instance, **kwargs):
    for field_name in TRACKED_FILE_FIELDS.get(sender, ()): 
        field_file = getattr(instance, field_name, None)
        _delete_storage_file(getattr(field_file, "name", "") if field_file else "")


@receiver(post_delete, sender=Photo)
def keep_album_cover_synced_on_photo_delete(sender, instance, **kwargs):
    if not instance.album_id:
        return

    removed_name = getattr(getattr(instance, "image", None), "name", "")
    if not removed_name:
        return

    try:
        album = Album.objects.get(pk=instance.album_id)
    except Album.DoesNotExist:
        return

    current_cover_name = getattr(getattr(album, "cover", None), "name", "")
    if current_cover_name != removed_name:
        return

    replacement = album.photos.order_by("-featured", "-created", "-pk").first()
    album.cover = replacement.image.name if replacement and replacement.image else None
    album.save(update_fields=["cover", "updated"])