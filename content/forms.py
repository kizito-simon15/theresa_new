from __future__ import annotations

from django import forms
from django.forms import BaseInlineFormSet, inlineformset_factory
from django.utils import timezone

from .models import Album, Attachment, Category, Photo, Post
from .services import get_or_create_category, get_or_create_default_album, normalize_publish_state


IMAGE_ACCEPT = ".jpg,.jpeg,.png,.webp,.gif,image/*"
ATTACHMENT_ACCEPT = ".jpg,.jpeg,.png,.webp,.gif,.pdf,.mp4,.mov,.m4v,.avi,.webm,video/*,application/pdf"


def _now_local_minute():
    return timezone.localtime(timezone.now()).replace(second=0, microsecond=0)


class StyledModelForm(forms.ModelForm):
    text_input_class = "form-control"
    select_class = "form-select"
    checkbox_class = "form-check-input"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        for name, field in self.fields.items():
            widget = field.widget
            current_class = widget.attrs.get("class", "")

            if isinstance(widget, forms.CheckboxInput):
                widget.attrs["class"] = f"{current_class} {self.checkbox_class}".strip()
            elif isinstance(widget, (forms.Select, forms.SelectMultiple)):
                widget.attrs["class"] = f"{current_class} {self.select_class}".strip()
            else:
                widget.attrs["class"] = f"{current_class} {self.text_input_class}".strip()

            if field.required and not isinstance(widget, forms.CheckboxInput):
                widget.attrs.setdefault("required", True)

            if name == "cover":
                widget.attrs.setdefault("accept", IMAGE_ACCEPT)
            elif name == "image":
                widget.attrs.setdefault("accept", IMAGE_ACCEPT)
            elif name == "file":
                widget.attrs.setdefault("accept", ATTACHMENT_ACCEPT)


class PublishableFormMixin:
    publish_at = forms.DateTimeField(
        required=False,
        input_formats=["%Y-%m-%dT%H:%M"],
        widget=forms.DateTimeInput(
            format="%Y-%m-%dT%H:%M",
            attrs={"type": "datetime-local", "step": "60"},
        ),
        label="Publish at",
        help_text="Leave blank to use the current time.",
    )

    def _init_publish_at(self):
        field = self.fields["publish_at"]
        now_local = _now_local_minute()

        if self.instance and getattr(self.instance, "pk", None) and getattr(self.instance, "publish_at", None):
            current = timezone.localtime(self.instance.publish_at).replace(second=0, microsecond=0)
            self.initial.setdefault("publish_at", current)
        else:
            self.initial.setdefault("publish_at", now_local)

        if not (self.instance and getattr(self.instance, "pk", None)):
            field.widget.attrs.setdefault("min", now_local.strftime("%Y-%m-%dT%H:%M"))

    def clean_publish_at(self):
        dt = self.cleaned_data.get("publish_at")
        if not dt:
            return _now_local_minute()
        return dt.replace(second=0, microsecond=0)

    def _normalize_publish_fields(self, cleaned_data: dict):
        publish_at = cleaned_data.get("publish_at") or _now_local_minute()
        cleaned_data["publish_at"] = publish_at.replace(second=0, microsecond=0)
        return cleaned_data


class PostForm(PublishableFormMixin, StyledModelForm):
    new_category = forms.CharField(
        required=False,
        label="New Category (optional)",
        max_length=100,
        widget=forms.TextInput(
            attrs={
                "placeholder": "e.g. Admissions, Results, Events",
                "autocomplete": "off",
            }
        ),
    )

    class Meta:
        model = Post
        fields = [
            "title",
            "kind",
            "status",
            "publish_at",
            "pinned",
            "is_public",
            "category",
            "summary",
            "body",
            "cover",
            "video_url",
        ]
        widgets = {
            "title": forms.TextInput(attrs={"placeholder": "Post title"}),
            "summary": forms.TextInput(attrs={"placeholder": "Short summary (optional)"}),
            "body": forms.Textarea(attrs={"rows": 10, "placeholder": "Write content..."}),
            "cover": forms.ClearableFileInput(),
            "video_url": forms.URLInput(attrs={"placeholder": "https://... (optional)"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["category"].queryset = Category.objects.order_by("name")
        self.fields["category"].required = False
        self._init_publish_at()
        self._pending_category_name = ""

    def clean_title(self):
        return (self.cleaned_data.get("title") or "").strip()

    def clean_summary(self):
        return (self.cleaned_data.get("summary") or "").strip()

    def clean_video_url(self):
        return (self.cleaned_data.get("video_url") or "").strip()

    def clean(self):
        cleaned = super().clean()
        cleaned = self._normalize_publish_fields(cleaned)
        self._pending_category_name = (cleaned.get("new_category") or "").strip()

        category = cleaned.get("category")
        if self._pending_category_name and category and category.name.lower() == self._pending_category_name.lower():
            self._pending_category_name = ""

        return cleaned

    def save(self, commit=True):
        obj = super().save(commit=False)

        if self._pending_category_name and not obj.category_id:
            obj.category = get_or_create_category(self._pending_category_name)

        if getattr(obj, "publish_at", None):
            obj.publish_at = timezone.localtime(obj.publish_at).replace(second=0, microsecond=0)

        normalize_publish_state(obj)

        if commit:
            obj.save()
            self.save_m2m()
        return obj


class AlbumForm(PublishableFormMixin, StyledModelForm):
    new_category = forms.CharField(
        required=False,
        label="New Category (optional)",
        max_length=100,
        widget=forms.TextInput(
            attrs={
                "placeholder": "e.g. Events, Graduations",
                "autocomplete": "off",
            }
        ),
    )

    class Meta:
        model = Album
        fields = [
            "name",
            "category",
            "description",
            "cover",
            "featured",
            "is_graduations",
            "is_public",
            "status",
            "publish_at",
        ]
        widgets = {
            "name": forms.TextInput(attrs={"placeholder": "Album name"}),
            "description": forms.Textarea(attrs={"rows": 3, "placeholder": "Optional description"}),
            "cover": forms.ClearableFileInput(),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["category"].queryset = Category.objects.order_by("name")
        self.fields["category"].required = False
        self._init_publish_at()
        self._pending_category_name = ""

    def clean_name(self):
        return (self.cleaned_data.get("name") or "").strip()

    def clean(self):
        cleaned = super().clean()
        cleaned = self._normalize_publish_fields(cleaned)
        self._pending_category_name = (cleaned.get("new_category") or "").strip()

        category = cleaned.get("category")
        if self._pending_category_name and category and category.name.lower() == self._pending_category_name.lower():
            self._pending_category_name = ""

        return cleaned

    def save(self, commit=True):
        obj = super().save(commit=False)

        if self._pending_category_name and not obj.category_id:
            obj.category = get_or_create_category(self._pending_category_name)

        if getattr(obj, "publish_at", None):
            obj.publish_at = timezone.localtime(obj.publish_at).replace(second=0, microsecond=0)

        normalize_publish_state(obj)

        if commit:
            obj.save()
            self.save_m2m()
        return obj


class PhotoForm(StyledModelForm):
    album = forms.ModelChoiceField(
        queryset=Album.objects.none(),
        required=False,
        help_text="Optional. If left empty, the photo goes to the General album.",
    )
    new_album = forms.CharField(
        required=False,
        label="New Album (optional)",
        max_length=120,
        widget=forms.TextInput(
            attrs={
                "placeholder": "e.g. Sports Day 2026",
                "autocomplete": "off",
            }
        ),
    )
    new_category = forms.CharField(
        required=False,
        label="New Category for the new album (optional)",
        max_length=100,
        widget=forms.TextInput(
            attrs={
                "placeholder": "e.g. Events",
                "autocomplete": "off",
            }
        ),
    )

    class Meta:
        model = Photo
        fields = ["album", "image", "caption", "featured", "is_public"]
        widgets = {
            "image": forms.ClearableFileInput(),
            "caption": forms.TextInput(attrs={"placeholder": "Caption (optional)"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["album"].queryset = Album.objects.order_by("-featured", "-publish_at", "name")
        self._pending_album_name = ""
        self._pending_category_name = ""

    def clean_caption(self):
        return (self.cleaned_data.get("caption") or "").strip()

    def clean(self):
        cleaned = super().clean()
        self._pending_album_name = (cleaned.get("new_album") or "").strip()
        self._pending_category_name = (cleaned.get("new_category") or "").strip()

        selected_album = cleaned.get("album")
        if selected_album and self._pending_album_name:
            self._pending_album_name = ""
            self._pending_category_name = ""

        if not selected_album and self._pending_category_name and not self._pending_album_name:
            self.add_error("new_album", "Enter a new album name before adding a new album category.")

        return cleaned

    def save(self, commit=True):
        obj = super().save(commit=False)

        if not obj.album_id:
            if self._pending_album_name:
                category = get_or_create_category(self._pending_category_name) if self._pending_category_name else None
                existing = Album.objects.filter(name__iexact=self._pending_album_name).first()
                obj.album = existing or Album.objects.create(
                    name=self._pending_album_name,
                    category=category,
                    is_public=True,
                    featured=False,
                    status=Album.Status.DRAFT,
                    publish_at=timezone.now(),
                )
            else:
                obj.album = get_or_create_default_album()

        if commit:
            obj.save()
            self.save_m2m()
        return obj


class AttachmentInlineForm(StyledModelForm):
    class Meta:
        model = Attachment
        fields = ("file", "caption")
        widgets = {
            "file": forms.ClearableFileInput(),
            "caption": forms.TextInput(attrs={"placeholder": "Caption (optional)"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance and getattr(self.instance, "pk", None):
            self.fields["file"].required = False

    def clean_caption(self):
        return (self.cleaned_data.get("caption") or "").strip()

    def clean(self):
        cleaned = super().clean()

        if cleaned.get("DELETE"):
            return cleaned

        file_obj = cleaned.get("file")
        caption = cleaned.get("caption")

        if not getattr(self.instance, "pk", None):
            if not file_obj and not caption:
                self.empty_permitted = True
                return cleaned
            if caption and not file_obj:
                self.add_error("file", "Upload a file for this attachment row or remove the caption.")

        return cleaned


class BaseAttachmentInlineFormSet(BaseInlineFormSet):
    def clean(self):
        super().clean()
        if any(self.errors):
            return

        for form in self.forms:
            if not hasattr(form, "cleaned_data"):
                continue
            if form.cleaned_data.get("DELETE"):
                continue

            file_obj = form.cleaned_data.get("file")
            caption = form.cleaned_data.get("caption")

            if not getattr(form.instance, "pk", None) and not file_obj and not caption:
                form.empty_permitted = True


AttachmentFormSet = inlineformset_factory(
    Post,
    Attachment,
    form=AttachmentInlineForm,
    formset=BaseAttachmentInlineFormSet,
    fields=("file", "caption"),
    extra=2,
    can_delete=True,
)