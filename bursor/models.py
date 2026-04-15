# apps/bursor/models.py
from __future__ import annotations
from django.db import models, transaction
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.contrib.auth import get_user_model
from django.utils import timezone
from django.core.exceptions import PermissionDenied, ValidationError
from apps.students.models import Student
from apps.corecode.models import AcademicSession, Installment
from apps.finance.models import Invoice
from accounts.models import ParentUser

User = get_user_model()

class BursorAnswer(models.Model):
    student = models.ForeignKey(Student, on_delete=models.CASCADE, default=None)
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE)
    session = models.ForeignKey(AcademicSession, on_delete=models.CASCADE, default=None)
    installment = models.ForeignKey(Installment, on_delete=models.CASCADE, default=None)
    parent = models.ForeignKey(ParentUser, on_delete=models.CASCADE)
    answer = models.TextField(blank=True)  # Allow blank text answers if only audio is provided
    audio_answer = models.FileField(upload_to='bursor_audio_answers/', blank=True, null=True)  # Audio field
    date_commented = models.DateTimeField(auto_now_add=True)
    date_updated_comments = models.DateTimeField(auto_now=True)
    satisfied = models.BooleanField(default=False)

    def __str__(self):
        return f"Answer for Invoice {self.invoice.id} by {self.parent.username}"

class BursorApproval(models.Model):
    """Model for Bursar (superuser) approvals of expenditures."""
    STATUS_PENDING = 'pending'
    STATUS_APPROVED = 'approved'
    STATUS_REJECTED = 'rejected'
    STATUS_CHOICES = [
        (STATUS_PENDING, 'Pending'),
        (STATUS_APPROVED, 'Approved'),
        (STATUS_REJECTED, 'Rejected'),
    ]

    content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE)
    object_id = models.PositiveIntegerField()
    content_object = GenericForeignKey("content_type", "object_id")
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_PENDING)
    approved_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="bursor_approvals_approved")
    approved_at = models.DateTimeField(null=True, blank=True)
    rejected_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="bursor_approvals_rejected")
    rejected_at = models.DateTimeField(null=True, blank=True)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Bursar Approval"
        verbose_name_plural = "Bursar Approvals"
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['content_type', 'object_id']),
            models.Index(fields=['status']),
        ]

    def __str__(self):
        return f"{self.get_status_display()} for {self.content_object} by {self.approved_by or self.rejected_by or 'Pending'}"

    @transaction.atomic
    def approve(self, user):
        if not user.is_superuser:
            raise PermissionDenied("Only superusers can approve.")
        if self.status != self.STATUS_PENDING:
            raise ValidationError("Only pending approvals can be approved.")
        self.status = self.STATUS_APPROVED
        self.approved_by = user
        self.approved_at = timezone.now()
        self.save()

    @transaction.atomic
    def reject(self, user):
        if not user.is_superuser:
            raise PermissionDenied("Only superusers can reject.")
        if self.status != self.STATUS_PENDING:
            raise ValidationError("Only pending approvals can be rejected.")
        self.status = self.STATUS_REJECTED
        self.rejected_by = user
        self.rejected_at = timezone.now()
        self.save()