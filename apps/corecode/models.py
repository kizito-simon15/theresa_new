from __future__ import annotations

from django.db import models, transaction
from django.db.models import Q


class SiteConfig(models.Model):
    # Unique key prevents duplicates
    key = models.SlugField(unique=True)
    value = models.CharField(max_length=200)

    class Meta:
        ordering = ["key"]

    def __str__(self) -> str:
        return self.key


class _SingleCurrentMixin(models.Model):
    """
    Abstract helper: if current=True, automatically unset current on all other rows.
    Keeps DB constraint + model-level enforcement (NO signals needed).
    """
    current = models.BooleanField(default=False)

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        # If this row is set as current, make all others non-current atomically
        if getattr(self, "current", False):
            with transaction.atomic():
                self.__class__.objects.exclude(pk=self.pk).update(current=False)
                return super().save(*args, **kwargs)
        return super().save(*args, **kwargs)


class AcademicSession(_SingleCurrentMixin, models.Model):
    name = models.CharField(max_length=200, unique=True)

    class Meta:
        ordering = ["-name"]
        constraints = [
            models.UniqueConstraint(
                fields=["current"],
                condition=Q(current=True),
                name="only_one_current_session",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class AcademicTerm(_SingleCurrentMixin, models.Model):
    name = models.CharField(max_length=20, unique=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["current"],
                condition=Q(current=True),
                name="only_one_current_term",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class ExamType(_SingleCurrentMixin, models.Model):
    name = models.CharField(max_length=50, unique=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["current"],
                condition=Q(current=True),
                name="only_one_current_exam",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class Installment(_SingleCurrentMixin, models.Model):
    name = models.CharField(max_length=50, unique=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["current"],
                condition=Q(current=True),
                name="only_one_current_installment",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class Subject(models.Model):
    name = models.CharField(max_length=200, unique=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class StudentClass(models.Model):
    name = models.CharField(max_length=200, unique=True)

    class Meta:
        verbose_name = "Class"
        verbose_name_plural = "Classes"
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class Signature(models.Model):
    name = models.CharField(max_length=255)
    signature_image = models.ImageField(upload_to="signatures/")

    class Meta:
        ordering = ["-id"]

    def __str__(self) -> str:
        return self.name
