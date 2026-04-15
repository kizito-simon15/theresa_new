from django.urls import path

from .views import (
    PublicAlbumListView,
    PublicPhotoListView,
    PublicPostDetailView,
    PublicPostListView,
    StaffAlbumCreateView,
    StaffAlbumDeleteView,
    StaffAlbumListView,
    StaffAlbumUpdateView,
    StaffAttachmentDeleteView,
    StaffContentDashboardView,
    StaffPhotoDeleteView,
    StaffPhotoUploadView,
    StaffPostCreateView,
    StaffPostDeleteView,
    StaffPostListView,
    StaffPostPreviewView,
    StaffPostUpdateView,
    create_category_ajax,
    post_set_status,
    post_toggle_pin,
    posts_bulk_delete,
    post_set_kind,
)

app_name = "content"

urlpatterns = [
    # =====================================================
    # STAFF DASHBOARD
    # =====================================================
    path("staff/", StaffContentDashboardView.as_view(), name="staff_dashboard"),

    # =====================================================
    # STAFF POSTS
    # =====================================================
    path("staff/posts/", StaffPostListView.as_view(), name="staff_post_list"),
    path("staff/posts/new/", StaffPostCreateView.as_view(), name="staff_post_create"),
    path("staff/posts/<slug:slug>/preview/", StaffPostPreviewView.as_view(), name="staff_post_preview"),
    path("staff/posts/<slug:slug>/edit/", StaffPostUpdateView.as_view(), name="staff_post_update"),
    path("staff/posts/<slug:slug>/delete/", StaffPostDeleteView.as_view(), name="staff_post_delete"),

    # =====================================================
    # STAFF ALBUMS
    # =====================================================
    path("staff/albums/", StaffAlbumListView.as_view(), name="staff_album_list"),
    path("staff/albums/new/", StaffAlbumCreateView.as_view(), name="staff_album_create"),
    path("staff/albums/<slug:slug>/edit/", StaffAlbumUpdateView.as_view(), name="staff_album_update"),
    path("staff/albums/<slug:slug>/delete/", StaffAlbumDeleteView.as_view(), name="staff_album_delete"),

    # =====================================================
    # STAFF MEDIA
    # =====================================================
    path("staff/photos/upload/", StaffPhotoUploadView.as_view(), name="staff_photo_upload"),
    path("staff/photos/<int:pk>/delete/", StaffPhotoDeleteView.as_view(), name="staff_photo_delete"),
    path("staff/attachments/<int:pk>/delete/", StaffAttachmentDeleteView.as_view(), name="staff_attachment_delete"),

    # =====================================================
    # STAFF AJAX
    # =====================================================
    path("staff/posts/<int:pk>/toggle-pin/", post_toggle_pin, name="staff_post_toggle_pin"),
    path("staff/posts/<int:pk>/set-status/", post_set_status, name="staff_post_set_status"),
    path("staff/posts/bulk-delete/", posts_bulk_delete, name="staff_posts_bulk_delete"),
    path("staff/category/create-ajax/", create_category_ajax, name="staff_create_category_ajax"),

    # =====================================================
    # LEGACY ALIASES
    # Keep these BEFORE public dynamic slug routes
    # =====================================================
    path("dashboard/", StaffContentDashboardView.as_view(), name="dashboard"),

    path("post/new/", StaffPostCreateView.as_view(), name="post_create"),
    path("post/<slug:slug>/preview/", StaffPostPreviewView.as_view(), name="post_preview"),
    path("post/<slug:slug>/edit/", StaffPostUpdateView.as_view(), name="post_update"),
    path("post/<slug:slug>/delete/", StaffPostDeleteView.as_view(), name="post_delete"),
    path("post/<int:pk>/toggle-pin/", post_toggle_pin, name="post_toggle_pin"),
    path("post/<int:pk>/set-status/", post_set_status, name="post_set_status"),
    path("post/bulk-delete/", posts_bulk_delete, name="posts_bulk_delete"),
    path("category/create-ajax/", create_category_ajax, name="create_category_ajax"),

    path("gallery/new/", StaffAlbumCreateView.as_view(), name="album_create"),
    path("gallery/<slug:slug>/edit/", StaffAlbumUpdateView.as_view(), name="album_update"),
    path("gallery/<slug:slug>/delete/", StaffAlbumDeleteView.as_view(), name="album_delete"),
    path("gallery/photo/upload/", StaffPhotoUploadView.as_view(), name="photo_upload"),
    path("gallery/photo/<int:pk>/delete/", StaffPhotoDeleteView.as_view(), name="photo_delete"),
    path("attachment/<int:pk>/delete/", StaffAttachmentDeleteView.as_view(), name="attachment_delete"),
    path("staff/posts/<int:pk>/set-kind/", post_set_kind, name="staff_post_set_kind"),

    # =====================================================
    # PUBLIC
    # Keep dynamic public slug routes LAST
    # =====================================================
    path("blog/", PublicPostListView.as_view(), {"kind": "blog"}, name="post_list"),
    path("updates/", PublicPostListView.as_view(), {"kind": "updates"}, name="announcements"),

    path("gallery/", PublicAlbumListView.as_view(), name="album_list"),
    path("gallery/category/<slug:category_slug>/", PublicAlbumListView.as_view(), name="album_list_by_category"),

    path("post/<slug:slug>/", PublicPostDetailView.as_view(), name="post_detail"),
    path("gallery/<slug:slug>/", PublicPhotoListView.as_view(), name="photo_list"),
    path("post/<int:pk>/set-kind/", post_set_kind, name="post_set_kind"),
]