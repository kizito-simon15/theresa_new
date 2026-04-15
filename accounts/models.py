from __future__ import annotations

from django.conf import settings
from django.contrib.auth.models import AbstractBaseUser, BaseUserManager, PermissionsMixin
from django.db import models
from django.db.models.signals import post_save
from django.dispatch import receiver


class CustomUserManager(BaseUserManager):
    def create_user(self, username, password=None, **extra_fields):
        if not username:
            raise ValueError("The Username field must be set")

        username = str(username).strip().upper()
        user = self.model(username=username, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, username, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        extra_fields.setdefault("is_active", True)
        return self.create_user(username, password, **extra_fields)


class CustomUser(AbstractBaseUser, PermissionsMixin):
    username = models.CharField(max_length=10, unique=True)
    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)
    language = models.CharField(max_length=10, choices=settings.LANGUAGES, default="en")
    profile_picture = models.ImageField(upload_to="profile_pics/", null=True, blank=True)

    objects = CustomUserManager()

    USERNAME_FIELD = "username"

    def __str__(self):
        return self.username


class ParentUser(CustomUser):
    student = models.OneToOneField(
        "students.Student",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        default=None,
    )
    parent_first_name = models.CharField(max_length=200, blank=True, null=True)
    parent_middle_name = models.CharField(max_length=200, blank=True, null=True)
    parent_last_name = models.CharField(max_length=200, blank=True, null=True)

    def __str__(self):
        full_name = " ".join(
            [x for x in [self.parent_first_name, self.parent_middle_name, self.parent_last_name] if x]
        ).strip()
        if self.student:
            return f"{full_name or self.username} - Parent of {self.student}"
        return full_name or self.username


class TeacherUser(CustomUser):
    staff = models.OneToOneField("staffs.Staff", on_delete=models.CASCADE, default=None)

    def __str__(self):
        return f"{self.username} (Teacher)"


class BursorUser(CustomUser):
    staff = models.OneToOneField("staffs.Staff", on_delete=models.CASCADE, default=None)

    def __str__(self):
        return f"{self.username} (Bursor)"


class SecretaryUser(CustomUser):
    staff = models.OneToOneField("staffs.Staff", on_delete=models.CASCADE, default=None)

    def __str__(self):
        return f"{self.username} (Secretary)"


class AcademicUser(CustomUser):
    staff = models.OneToOneField("staffs.Staff", on_delete=models.CASCADE, default=None)

    def __str__(self):
        return f"{self.username} (Academic)"


class HeadTeacherUser(CustomUser):
    staff = models.OneToOneField(
        "staffs.Staff",
        on_delete=models.CASCADE,
        related_name="headteacher_account",
        help_text="Staff record belonging to this head-teacher",
    )

    class Meta:
        verbose_name = "Head-Teacher Account"
        verbose_name_plural = "Head-Teacher Accounts"

    def __str__(self):
        return f"{self.username} (Head-Teacher)"


class UserProfile(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="profile")
    avatar = models.ImageField(upload_to="profiles/avatars/", blank=True, null=True)
    full_name = models.CharField(max_length=200, blank=True)
    phone = models.CharField(max_length=32, blank=True, help_text="e.g. +2557XXXXXXXX")
    whatsapp = models.CharField(max_length=32, blank=True)
    address = models.TextField(blank=True)
    bio = models.TextField(blank=True)
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["user__username"]

    def __str__(self):
        return f"Profile of {self.user.username}"


@receiver(post_save, sender=CustomUser)
def create_or_update_user_profile(sender, instance, created, **kwargs):
    if created:
        UserProfile.objects.get_or_create(user=instance)
    else:
        UserProfile.objects.get_or_create(user=instance)