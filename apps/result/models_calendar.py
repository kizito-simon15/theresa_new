# apps/result/models_calendar.py
from __future__ import annotations

from django.db import models
from apps.corecode.models import AcademicSession, AcademicTerm


class SchoolTermDates(models.Model):
    session = models.ForeignKey(AcademicSession, on_delete=models.CASCADE)
    term    = models.ForeignKey(AcademicTerm,   on_delete=models.CASCADE)

    closing_date     = models.DateField(null=True, blank=True)
    reopening_date   = models.DateField(null=True, blank=True)
    next_term_begins = models.DateField(null=True, blank=True)

    note = models.CharField(max_length=255, blank=True)

    active     = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [("session", "term")]
        ordering = ["-session_id", "-term_id"]

    def __str__(self):
        return f"{self.session} / {self.term}"
