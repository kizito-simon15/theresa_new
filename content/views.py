from __future__ import annotations

from datetime import timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import CharField, Count, F, OuterRef, Q, Subquery, Value
from django.db.models.functions import Coalesce, NullIf
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.views.decorators.http import require_POST
from django.views.generic import CreateView, DeleteView, DetailView, ListView, TemplateView, UpdateView

from .forms import AlbumForm, AttachmentFormSet, PhotoForm, PostForm
from .mixins import StaffRequiredMixin, is_content_staff
from .models import Album, Attachment, Category, Photo, Post
from .services import (
    build_dashboard_payload,
    get_or_create_category,
    normalize_publish_state,
    public_post_queryset,
    resolve_post_status,
    safe_delete_fieldfile,
)


# =========================================================
# Helpers
# =========================================================
def _annotate_album_cover_path(qs, public_photos_only: bool):
    photo_qs = Photo.objects.filter(album=OuterRef("pk"))
    if public_photos_only:
        photo_qs = photo_qs.filter(is_public=True)
    photo_qs = photo_qs.order_by("-featured", "-created", "-pk").values("image")[:1]

    return qs.annotate(
        cover_path=Coalesce(
            NullIf(F("cover"), Value(""), output_field=CharField()),
            Subquery(photo_qs, output_field=CharField()),
            output_field=CharField(),
        )
    )

def _can_manage_content(request) -> bool:
    return is_content_staff(getattr(request, "user", None))


def _parse_ids_from_request(request) -> list[int]:
    values: list[str] = []

    values.extend(request.POST.getlist("ids"))
    raw = (request.POST.get("ids") or "").strip()
    if raw:
        values.extend([part.strip() for part in raw.split(",")])

    seen: set[int] = set()
    result: list[int] = []
    for value in values:
        if value.isdigit():
            pk = int(value)
            if pk not in seen:
                seen.add(pk)
                result.append(pk)
    return result


def _album_status_from_request(raw: str | None) -> str:
    value = (raw or "").strip().upper()
    allowed = {
        Album.Status.DRAFT,
        Album.Status.SCHEDULED,
        Album.Status.PUBLISHED,
        "DRAFT",
        "SCHEDULED",
        "SCHED",
        "PUBLISHED",
        "PUB",
    }
    if value not in allowed:
        return ""

    mapping = {
        "DRAFT": Album.Status.DRAFT,
        Album.Status.DRAFT: Album.Status.DRAFT,
        "SCHEDULED": Album.Status.SCHEDULED,
        "SCHED": Album.Status.SCHEDULED,
        Album.Status.SCHEDULED: Album.Status.SCHEDULED,
        "PUBLISHED": Album.Status.PUBLISHED,
        "PUB": Album.Status.PUBLISHED,
        Album.Status.PUBLISHED: Album.Status.PUBLISHED,
    }
    return mapping.get(value, "")


def _staff_json_guard(request):
    if not _can_manage_content(request):
        return JsonResponse({"ok": False, "error": "Forbidden"}, status=403)
    return None


class StaffDeleteMixin(StaffRequiredMixin, DeleteView):
    template_name = "content/staff/confirm_delete.html"
    success_url_name: str | None = None
    success_message = "Deleted successfully."
    object_label = "item"

    def get_success_url(self):
        if not self.success_url_name:
            return reverse("content:staff_dashboard")
        return reverse(self.success_url_name)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.setdefault("object_label", self.object_label)
        return ctx

    def cleanup_before_delete(self):
        return None

    def form_valid(self, form):
        self.object = self.get_object()
        self.cleanup_before_delete()
        messages.success(self.request, self.success_message)
        return super().form_valid(form)


# =========================================================
# PUBLIC SIDE
# =========================================================
class PublicPostListView(ListView):
    model = Post
    paginate_by = 12
    template_name = "content/public/post_list.html"

    def get_kind_mode(self) -> str:
        raw = (self.kwargs.get("kind") or "blog").strip().lower()
        return "updates" if raw in {"updates", "announcements"} else "blog"

    def get_queryset(self):
        kind_mode = self.get_kind_mode()
        q = (self.request.GET.get("q") or "").strip()
        cat = (self.request.GET.get("cat") or "").strip()
        return public_post_queryset(kind_mode=kind_mode, q=q, category_slug=cat)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["kind_mode"] = self.get_kind_mode()
        ctx["categories"] = Category.objects.order_by("name")
        ctx["active_cat"] = (self.request.GET.get("cat") or "").strip()
        ctx["q"] = (self.request.GET.get("q") or "").strip()
        ctx["preview_mode"] = False
        ctx["can_manage_content"] = _can_manage_content(self.request)
        return ctx


class PublicPostDetailView(DetailView):
    model = Post
    template_name = "content/public/post_detail.html"
    slug_url_kwarg = "slug"

    def get_queryset(self):
        return (
            Post.objects.published()
            .select_related("category", "author")
            .prefetch_related("attachments")
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        post: Post = self.object
        ctx["related_posts"] = (
            Post.objects.published()
            .filter(kind=post.kind)
            .exclude(pk=post.pk)
            .select_related("category")
            .order_by("-pinned", "-publish_at", "-created")[:6]
        )
        ctx["preview_mode"] = False
        ctx["can_manage_content"] = _can_manage_content(self.request)
        return ctx


class StaffPostPreviewView(StaffRequiredMixin, DetailView):
    model = Post
    template_name = "content/public/post_detail.html"
    slug_url_kwarg = "slug"

    def get_queryset(self):
        return (
            Post.objects.select_related("category", "author")
            .prefetch_related("attachments")
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        post: Post = self.object
        ctx["related_posts"] = (
            Post.objects.filter(kind=post.kind)
            .exclude(pk=post.pk)
            .select_related("category")
            .order_by("-pinned", "-publish_at", "-created")[:6]
        )
        ctx["preview_mode"] = True
        ctx["can_manage_content"] = True
        return ctx


class PublicAlbumListView(ListView):
    model = Album
    paginate_by = 9
    template_name = "content/public/album_list.html"

    def get_queryset(self):
        category_slug = self.kwargs.get("category_slug")
        q = (self.request.GET.get("q") or "").strip()

        base = Album.objects.published().select_related("category")
        base = _annotate_album_cover_path(base, public_photos_only=True)

        qs = (
            base.annotate(
                photo_count=Count("photos", filter=Q(photos__is_public=True)),
            )
            .order_by("-featured", "-publish_at", "-created")
        )

        if category_slug:
            category = get_object_or_404(Category, slug=category_slug)
            qs = qs.filter(category=category)

        if q:
            qs = qs.filter(
                Q(name__icontains=q)
                | Q(description__icontains=q)
                | Q(category__name__icontains=q)
            )

        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["categories"] = Category.objects.order_by("name")
        ctx["q"] = (self.request.GET.get("q") or "").strip()
        ctx["can_manage_content"] = _can_manage_content(self.request)

        if self.kwargs.get("category_slug"):
            ctx["current_category"] = get_object_or_404(
                Category,
                slug=self.kwargs["category_slug"],
            )

        return ctx


class PublicPhotoListView(ListView):
    model = Photo
    paginate_by = 24
    template_name = "content/public/photo_list.html"

    def get_queryset(self):
        self.album = get_object_or_404(
            Album.objects.published().select_related("category"),
            slug=self.kwargs.get("slug"),
        )
        qs = self.album.photos.public().order_by("-featured", "-created", "-pk")

        q = (self.request.GET.get("q") or "").strip()
        if q:
            qs = qs.filter(caption__icontains=q)

        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["album"] = getattr(self, "album", None)
        ctx["q"] = (self.request.GET.get("q") or "").strip()
        ctx["can_manage_content"] = _can_manage_content(self.request)
        return ctx


# =========================================================
# STAFF DASHBOARD
# =========================================================
class StaffContentDashboardView(StaffRequiredMixin, TemplateView):
    template_name = "content/staff/dashboard.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        payload = build_dashboard_payload()
        ctx.update(
            kpi=payload.kpi,
            recent_posts=payload.recent_posts,
            recent_albums=payload.recent_albums,
            recent_photos=payload.recent_photos,
            posts_daily=payload.posts_daily,
            today=payload.today,
        )
        return ctx


# =========================================================
# STAFF POSTS
# =========================================================
class StaffPostListView(StaffRequiredMixin, ListView):
    model = Post
    paginate_by = 20
    template_name = "content/staff/post_list.html"

    def get_queryset(self):
        q = (self.request.GET.get("q") or "").strip()
        status = resolve_post_status(self.request.GET.get("status") or "")
        kind = (self.request.GET.get("kind") or "").strip()
        category = (self.request.GET.get("category") or "").strip()

        qs = (
            Post.objects.select_related("category", "author")
            .annotate(attachment_count=Count("attachments"))
        )

        if q:
            qs = qs.filter(
                Q(title__icontains=q)
                | Q(summary__icontains=q)
                | Q(body__icontains=q)
                | Q(category__name__icontains=q)
            )

        if status in {Post.Status.DRAFT, Post.Status.SCHEDULED, Post.Status.PUBLISHED}:
            qs = qs.filter(status=status)

        if kind in {Post.Kind.BLOG, Post.Kind.ANNOUNCEMENT, Post.Kind.RESULT}:
            qs = qs.filter(kind=kind)

        if category.isdigit():
            qs = qs.filter(category_id=int(category))

        return qs.order_by("-pinned", "-publish_at", "-updated", "-created")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            filters={
                "q": (self.request.GET.get("q") or "").strip(),
                "status": resolve_post_status(self.request.GET.get("status") or ""),
                "kind": (self.request.GET.get("kind") or "").strip(),
                "category": (self.request.GET.get("category") or "").strip(),
            },
            categories=Category.objects.order_by("name"),
            status_choices=Post.Status.choices,
            kind_choices=Post.Kind.choices,
        )
        return ctx


class StaffPostCreateView(StaffRequiredMixin, CreateView):
    model = Post
    form_class = PostForm
    template_name = "content/staff/post_form.html"

    def get_success_url(self):
        return reverse("content:staff_post_list")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["is_edit"] = False
        ctx["formset"] = kwargs.get("formset") or AttachmentFormSet(
            self.request.POST or None,
            self.request.FILES or None,
        )
        return ctx

    def form_valid(self, form):
        form.instance.author = self.request.user
        formset = AttachmentFormSet(self.request.POST or None, self.request.FILES or None)

        if not formset.is_valid():
            messages.error(self.request, "Please fix the attachment errors and try again.")
            return self.render_to_response(
                self.get_context_data(form=form, formset=formset)
            )

        with transaction.atomic():
            self.object = form.save()
            formset.instance = self.object

            attachments = formset.save(commit=False)

            for obj in formset.deleted_objects:
                safe_delete_fieldfile(getattr(obj, "file", None))
                obj.delete()

            for att in attachments:
                att.post = self.object
                if att.pk is None and (
                    not getattr(att, "file", None)
                    or not getattr(att.file, "name", "")
                ):
                    continue
                att.save()

            if hasattr(formset, "save_m2m"):
                formset.save_m2m()

        messages.success(self.request, "Post created successfully.")
        return redirect(self.get_success_url())


class StaffPostUpdateView(StaffRequiredMixin, UpdateView):
    model = Post
    form_class = PostForm
    template_name = "content/staff/post_form.html"
    slug_url_kwarg = "slug"

    def get_success_url(self):
        return reverse("content:staff_post_list")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["is_edit"] = True

        if "formset" in kwargs:
            ctx["formset"] = kwargs["formset"]
        elif self.request.method == "POST":
            ctx["formset"] = AttachmentFormSet(
                self.request.POST,
                self.request.FILES,
                instance=self.object,
            )
        else:
            ctx["formset"] = AttachmentFormSet(instance=self.object)

        ctx["preview_url"] = reverse(
            "content:staff_post_preview",
            kwargs={"slug": self.object.slug},
        )
        return ctx

    def form_valid(self, form):
        formset = AttachmentFormSet(
            self.request.POST,
            self.request.FILES,
            instance=self.object,
        )

        if not formset.is_valid():
            messages.error(self.request, "Please fix the attachment errors and try again.")
            return self.render_to_response(
                self.get_context_data(form=form, formset=formset)
            )

        with transaction.atomic():
            self.object = form.save()
            formset.instance = self.object

            attachments = formset.save(commit=False)

            for obj in formset.deleted_objects:
                safe_delete_fieldfile(getattr(obj, "file", None))
                obj.delete()

            for att in attachments:
                att.post = self.object
                if att.pk is None and (
                    not getattr(att, "file", None)
                    or not getattr(att.file, "name", "")
                ):
                    continue
                att.save()

            if hasattr(formset, "save_m2m"):
                formset.save_m2m()

        messages.success(self.request, "Post updated successfully.")
        return redirect(self.get_success_url())


class StaffPostDeleteView(StaffDeleteMixin):
    model = Post
    slug_url_kwarg = "slug"
    success_url_name = "content:staff_post_list"
    success_message = "Post deleted successfully."
    object_label = "post"

    def cleanup_before_delete(self):
        safe_delete_fieldfile(getattr(self.object, "cover", None))
        for attachment in self.object.attachments.all():
            safe_delete_fieldfile(getattr(attachment, "file", None))


# =========================================================
# STAFF ALBUMS
# =========================================================
class StaffAlbumListView(StaffRequiredMixin, ListView):
    model = Album
    paginate_by = 20
    template_name = "content/staff/album_list.html"

    def get_queryset(self):
        q = (self.request.GET.get("q") or "").strip()
        status = _album_status_from_request(self.request.GET.get("status") or "")

        qs = _annotate_album_cover_path(
            Album.objects.select_related("category", "created_by").all(),
            public_photos_only=False,
        )

        if q:
            qs = qs.filter(
                Q(name__icontains=q)
                | Q(description__icontains=q)
                | Q(category__name__icontains=q)
            )

        if status in {Album.Status.DRAFT, Album.Status.SCHEDULED, Album.Status.PUBLISHED}:
            qs = qs.filter(status=status)

        return (
            qs.annotate(
                photos_total=Count("photos"),
                photos_public=Count("photos", filter=Q(photos__is_public=True)),
            )
            .order_by("-featured", "-publish_at", "-created")
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            filters={
                "q": (self.request.GET.get("q") or "").strip(),
                "status": _album_status_from_request(self.request.GET.get("status") or ""),
            },
            status_choices=Album.Status.choices,
        )
        return ctx


class StaffAlbumCreateView(StaffRequiredMixin, CreateView):
    model = Album
    form_class = AlbumForm
    template_name = "content/staff/album_form.html"

    def get_success_url(self):
        return reverse("content:staff_album_list")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["is_edit"] = False
        return ctx

    def form_valid(self, form):
        form.instance.created_by = self.request.user
        response = super().form_valid(form)
        messages.success(self.request, "Album created successfully.")
        return response


class StaffAlbumUpdateView(StaffRequiredMixin, UpdateView):
    model = Album
    form_class = AlbumForm
    template_name = "content/staff/album_form.html"
    slug_url_kwarg = "slug"

    def get_success_url(self):
        return reverse("content:staff_album_list")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["is_edit"] = True
        return ctx

    def form_valid(self, form):
        response = super().form_valid(form)
        messages.success(self.request, "Album updated successfully.")
        return response


class StaffAlbumDeleteView(StaffDeleteMixin):
    model = Album
    slug_url_kwarg = "slug"
    success_url_name = "content:staff_album_list"
    success_message = "Album deleted successfully."
    object_label = "album"

    def cleanup_before_delete(self):
        safe_delete_fieldfile(getattr(self.object, "cover", None))
        for photo in self.object.photos.all():
            safe_delete_fieldfile(getattr(photo, "image", None))


# =========================================================
# STAFF PHOTOS / ATTACHMENTS
# =========================================================
class StaffPhotoUploadView(StaffRequiredMixin, CreateView):
    model = Photo
    form_class = PhotoForm
    template_name = "content/staff/photo_upload.html"
    success_url = reverse_lazy("content:staff_album_list")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["albums"] = Album.objects.order_by("-featured", "-publish_at", "-created")
        return ctx

    def form_valid(self, form):
        response = super().form_valid(form)
        messages.success(self.request, "Photo uploaded successfully.")
        return response


class StaffPhotoDeleteView(StaffDeleteMixin):
    model = Photo
    pk_url_kwarg = "pk"
    success_url_name = "content:staff_album_list"
    success_message = "Photo deleted successfully."
    object_label = "photo"

    def cleanup_before_delete(self):
        photo = self.object
        album = getattr(photo, "album", None)
        image_name = getattr(getattr(photo, "image", None), "name", "")

        if album and image_name:
            current_cover_name = getattr(getattr(album, "cover", None), "name", "")
            if current_cover_name == image_name:
                replacement = (
                    album.photos.exclude(pk=photo.pk)
                    .order_by("-featured", "-created", "-pk")
                    .first()
                )
                album.cover = replacement.image if replacement and replacement.image else None
                album.save(update_fields=["cover", "updated"])

        safe_delete_fieldfile(getattr(photo, "image", None))


class StaffAttachmentDeleteView(StaffDeleteMixin):
    model = Attachment
    pk_url_kwarg = "pk"
    success_url_name = "content:staff_post_list"
    success_message = "Attachment deleted successfully."
    object_label = "attachment"

    def cleanup_before_delete(self):
        safe_delete_fieldfile(getattr(self.object, "file", None))


# =========================================================
# STAFF AJAX
# =========================================================
@login_required
@require_POST
def post_toggle_pin(request, pk: int):
    denied = _staff_json_guard(request)
    if denied:
        return denied

    post = get_object_or_404(Post, pk=pk)
    post.pinned = not post.pinned
    post.save(update_fields=["pinned", "updated"])

    return JsonResponse(
        {
            "ok": True,
            "pinned": post.pinned,
            "message": "Pinned." if post.pinned else "Unpinned.",
        }
    )


@login_required
@require_POST
def post_set_status(request, pk: int):
    denied = _staff_json_guard(request)
    if denied:
        return denied

    post = get_object_or_404(Post, pk=pk)
    status = resolve_post_status(request.POST.get("status"))
    valid = {Post.Status.DRAFT, Post.Status.SCHEDULED, Post.Status.PUBLISHED}

    if status not in valid:
        return JsonResponse({"ok": False, "error": "Invalid status."}, status=400)

    now = timezone.now()
    post.status = status

    if status == Post.Status.PUBLISHED:
        if not post.publish_at or post.publish_at > now:
            post.publish_at = now
    elif status == Post.Status.SCHEDULED:
        if not post.publish_at or post.publish_at <= now:
            post.publish_at = now + timedelta(minutes=5)

    normalize_publish_state(post)
    post.save(update_fields=["status", "publish_at", "updated"])

    return JsonResponse(
        {
            "ok": True,
            "status": post.status,
            "status_display": post.get_status_display(),
            "publish_at": timezone.localtime(post.publish_at).strftime("%Y-%m-%d %H:%M")
            if post.publish_at
            else "",
        }
    )


@login_required
@require_POST
def posts_bulk_delete(request):
    denied = _staff_json_guard(request)
    if denied:
        return denied

    ids = _parse_ids_from_request(request)
    if not ids:
        return JsonResponse({"ok": False, "error": "No post IDs supplied."}, status=400)

    posts = Post.objects.filter(pk__in=ids).prefetch_related("attachments")
    deleted = 0

    with transaction.atomic():
        for post in posts:
            safe_delete_fieldfile(getattr(post, "cover", None))
            for attachment in post.attachments.all():
                safe_delete_fieldfile(getattr(attachment, "file", None))
            post.delete()
            deleted += 1

    return JsonResponse(
        {
            "ok": True,
            "deleted": deleted,
            "message": f"{deleted} post(s) deleted successfully.",
        }
    )


@login_required
@require_POST
def create_category_ajax(request):
    denied = _staff_json_guard(request)
    if denied:
        return denied

    name = (request.POST.get("name") or "").strip()

    if not name:
        return JsonResponse({"ok": False, "error": "Category name is required."}, status=400)

    if len(name) > 100:
        return JsonResponse({"ok": False, "error": "Category name is too long."}, status=400)

    existing = Category.objects.filter(name__iexact=name).first()
    if existing:
        return JsonResponse(
            {
                "ok": True,
                "created": False,
                "id": existing.id,
                "name": existing.name,
                "slug": existing.slug,
                "message": "Category already exists.",
            }
        )

    category = get_or_create_category(name)
    return JsonResponse(
        {
            "ok": True,
            "created": True,
            "id": category.id,
            "name": category.name,
            "slug": category.slug,
            "message": "Category created successfully.",
        }
    )
    
    
    
@login_required
@require_POST
def post_set_kind(request, pk: int):
    denied = _staff_json_guard(request)
    if denied:
        return denied

    post = get_object_or_404(Post, pk=pk)
    raw_kind = (request.POST.get("kind") or "").strip().upper()

    valid_map = {
        "BLOG": Post.Kind.BLOG,
        "POST": Post.Kind.BLOG,
        "ANN": Post.Kind.ANNOUNCEMENT,
        "ANNOUNCEMENT": Post.Kind.ANNOUNCEMENT,
        "UPDATE": Post.Kind.ANNOUNCEMENT,
        "RES": Post.Kind.RESULT,
        "RESULT": Post.Kind.RESULT,
        "RESULTS": Post.Kind.RESULT,
    }

    kind = valid_map.get(raw_kind)
    if not kind:
        return JsonResponse({"ok": False, "error": "Invalid kind."}, status=400)

    post.kind = kind
    post.save(update_fields=["kind", "updated"])

    return JsonResponse(
        {
            "ok": True,
            "kind": post.kind,
            "kind_display": post.get_kind_display(),
            "message": "Post type updated successfully.",
        }
    )