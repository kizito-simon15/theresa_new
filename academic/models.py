from __future__ import annotations

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from apps.corecode.models import (
    AcademicSession,
    AcademicTerm,
    ExamType,
    StudentClass,
    Subject,
)
from apps.result.models import ExamWindow
from apps.staffs.models import Staff
from apps.students.models import Student
from accounts.models import ParentUser


# ============================================================
# EXISTING LEGACY MODEL
# ============================================================

class AcademicAnswer(models.Model):
    session = models.ForeignKey(AcademicSession, on_delete=models.CASCADE)
    term = models.ForeignKey(AcademicTerm, on_delete=models.CASCADE)
    exam = models.ForeignKey(ExamType, on_delete=models.CASCADE)
    student = models.ForeignKey(Student, on_delete=models.CASCADE)

    answer = models.TextField(blank=True)
    audio_answer = models.FileField(
        upload_to="academic_audio_answers/",
        blank=True,
        null=True,
    )

    date_commented = models.DateTimeField(auto_now_add=True)
    date_updated_comments = models.DateTimeField(auto_now=True)
    mark_comment = models.BooleanField(default=False)

    class Meta:
        ordering = ["-date_commented", "-id"]

    def __str__(self):
        return f"Answer by {self.student} for {self.exam} in {self.term}, {self.session}"


# ============================================================
# ABSTRACT HELPERS
# ============================================================

class TimeStampedModel(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class AcademicParentScopedModel(TimeStampedModel):
    session = models.ForeignKey(
        AcademicSession,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    term = models.ForeignKey(
        AcademicTerm,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    exam = models.ForeignKey(
        ExamType,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    exam_window = models.ForeignKey(
        ExamWindow,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    student_class = models.ForeignKey(
        StudentClass,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    subject = models.ForeignKey(
        Subject,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    student = models.ForeignKey(
        Student,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )

    class Meta:
        abstract = True

    def sync_from_exam_window(self):
        if not self.exam_window_id:
            return
        self.session = self.exam_window.session
        self.term = self.exam_window.term
        self.exam = self.exam_window.exam_type

    def sync_from_student(self):
        if self.student_id and not self.student_class_id:
            self.student_class = getattr(self.student, "current_class", None)

    def clean_scope_consistency(self):
        if self.student_id:
            student_class = getattr(self.student, "current_class", None)
            if self.student_class_id and student_class and self.student_class_id != student_class.id:
                raise ValidationError({"student_class": "Darasa halilingani na mwanafunzi aliyochaguliwa."})

        if self.subject_id and self.student_class_id:
            class_subjects = getattr(self.student_class, "subjects", None)
            if hasattr(class_subjects, "filter"):
                if not class_subjects.filter(pk=self.subject_id).exists():
                    raise ValidationError({"subject": "Somo hili halihusiani na darasa lililochaguliwa."})

        if self.exam_window_id:
            if self.session_id and self.exam_window.session_id != self.session_id:
                raise ValidationError({"session": "Session haiendani na exam window."})
            if self.term_id and self.exam_window.term_id != self.term_id:
                raise ValidationError({"term": "Term haiendani na exam window."})
            if self.exam_id and self.exam_window.exam_type_id != self.exam_id:
                raise ValidationError({"exam": "Exam type haiendani na exam window."})


# ============================================================
# FORUMS CREATED/CONTROLLED BY ACADEMIC SIDE
# ============================================================

class AcademicParentForum(AcademicParentScopedModel):
    class ForumType(models.TextChoices):
        CLASS = "class", "Class Forum"
        SUBJECT = "subject", "Subject Forum"
        ANNOUNCEMENT_REPLY = "announcement_reply", "Announcement Reply Forum"
        SUPPORT = "support", "Support Forum"

    title = models.CharField(max_length=255)
    description = models.TextField(blank=True)

    forum_type = models.CharField(
        max_length=30,
        choices=ForumType.choices,
        default=ForumType.CLASS,
    )

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="academic_parent_forums_created",
    )
    moderated_by = models.ForeignKey(
        Staff,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="academic_parent_forums_moderated",
    )

    allow_parent_topics = models.BooleanField(default=True)
    allow_parent_replies = models.BooleanField(default=True)
    allow_teacher_reply = models.BooleanField(default=True)

    is_active = models.BooleanField(default=True)
    is_archived = models.BooleanField(default=False)

    class Meta:
        ordering = ["student_class", "subject", "-created_at", "-id"]
        verbose_name = "Academic Parent Forum"
        verbose_name_plural = "Academic Parent Forums"

    def __str__(self):
        if self.subject:
            return f"{self.title} - {self.student_class} - {self.subject}"
        if self.student_class:
            return f"{self.title} - {self.student_class}"
        return self.title

    def clean(self):
        self.sync_from_exam_window()
        self.sync_from_student()
        self.clean_scope_consistency()

        if self.forum_type == self.ForumType.SUBJECT and not self.subject_id:
            raise ValidationError({"subject": "Subject forum lazima iwe na somo."})

        if self.student_id and not self.student_class_id:
            raise ValidationError({"student_class": "Student forum inahitaji darasa la mwanafunzi."})

    def save(self, *args, **kwargs):
        self.sync_from_exam_window()
        self.sync_from_student()
        self.full_clean()
        return super().save(*args, **kwargs)


# ============================================================
# ANNOUNCEMENTS FROM ACADEMIC SIDE
# ============================================================

class AcademicParentAnnouncement(AcademicParentScopedModel):
    class ScopeType(models.TextChoices):
        ALL_PARENTS = "all_parents", "All Parents"
        CLASS = "class", "Class"
        SUBJECT_CLASS = "subject_class", "Subject + Class"
        SINGLE_STUDENT_PARENT = "single_student_parent", "Single Student Parent"
        SINGLE_PARENT = "single_parent", "Single Parent"

    title = models.CharField(max_length=255)
    body = models.TextField()
    attachment = models.FileField(
        upload_to="academic/parent_announcements/",
        blank=True,
        null=True,
    )

    scope_type = models.CharField(
        max_length=30,
        choices=ScopeType.choices,
    )

    target_parent = models.ForeignKey(
        ParentUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="academic_targeted_announcements",
    )

    posted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="academic_parent_announcements_posted",
    )

    pinned = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    publish_from = models.DateTimeField(default=timezone.now)
    publish_to = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-pinned", "-publish_from", "-created_at", "-id"]
        verbose_name = "Academic Parent Announcement"
        verbose_name_plural = "Academic Parent Announcements"

    def __str__(self):
        return self.title

    @property
    def is_published_now(self) -> bool:
        now = timezone.now()
        if not self.is_active:
            return False
        if self.publish_from and self.publish_from > now:
            return False
        if self.publish_to and self.publish_to < now:
            return False
        return True

    def clean(self):
        self.sync_from_exam_window()
        self.sync_from_student()
        self.clean_scope_consistency()

        if self.publish_from and self.publish_to and self.publish_to < self.publish_from:
            raise ValidationError({"publish_to": "Publish to haiwezi kuwa kabla ya publish from."})

        if self.scope_type == self.ScopeType.CLASS and not self.student_class_id:
            raise ValidationError({"student_class": "Tangazo la class lazima lichague darasa."})

        if self.scope_type == self.ScopeType.SUBJECT_CLASS:
            errors = {}
            if not self.student_class_id:
                errors["student_class"] = "Tangazo la subject_class lazima lichague darasa."
            if not self.subject_id:
                errors["subject"] = "Tangazo la subject_class lazima lichague somo."
            if errors:
                raise ValidationError(errors)

        if self.scope_type == self.ScopeType.SINGLE_STUDENT_PARENT and not self.student_id:
            raise ValidationError({"student": "Tangazo la single_student_parent lazima lichague mwanafunzi."})

        if self.scope_type == self.ScopeType.SINGLE_PARENT and not self.target_parent_id:
            raise ValidationError({"target_parent": "Tangazo la single_parent lazima lichague mzazi."})

    def save(self, *args, **kwargs):
        self.sync_from_exam_window()
        self.sync_from_student()
        self.full_clean()
        return super().save(*args, **kwargs)


# ============================================================
# COMMUNICATION RULES
# Academic side decides where parent chats/challenges should go
# ============================================================

class AcademicParentCommunicationRule(AcademicParentScopedModel):
    class Target(models.TextChoices):
        ACADEMIC = "academic", "Academic"
        CLASS_TEACHER = "class_teacher", "Class Teacher"
        SUBJECT_TEACHER = "subject_teacher", "Subject Teacher"
        SUPPORT = "support", "Support"
        ADMIN = "admin", "Admin"

    name = models.CharField(max_length=255, blank=True)
    target = models.CharField(max_length=30, choices=Target.choices)

    allow_chat = models.BooleanField(default=True)
    allow_challenge = models.BooleanField(default=True)
    allow_forum_post = models.BooleanField(default=True)

    assigned_staff = models.ForeignKey(
        Staff,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="academic_parent_comm_rules_assigned",
    )

    is_active = models.BooleanField(default=True)
    priority = models.PositiveIntegerField(default=100)

    class Meta:
        ordering = ["priority", "student_class", "subject", "target", "id"]
        verbose_name = "Academic Parent Communication Rule"
        verbose_name_plural = "Academic Parent Communication Rules"

    def __str__(self):
        label = self.name or self.get_target_display()
        parts = [label]
        if self.student_class:
            parts.append(str(self.student_class))
        if self.subject:
            parts.append(str(self.subject))
        return " - ".join(parts)

    def clean(self):
        self.sync_from_exam_window()
        self.sync_from_student()
        self.clean_scope_consistency()

        if self.target == self.Target.SUBJECT_TEACHER and not self.subject_id:
            raise ValidationError({"subject": "Subject teacher rule lazima liwe na somo."})

    def save(self, *args, **kwargs):
        self.sync_from_exam_window()
        self.sync_from_student()
        self.full_clean()
        return super().save(*args, **kwargs)


# ============================================================
# CHALLENGE ROUTING RULES
# ============================================================

class AcademicParentChallengeRoute(AcademicParentScopedModel):
    class ChallengeType(models.TextChoices):
        MARK_DISPUTE = "mark_dispute", "Mark Dispute"
        RESULT_EXPLANATION = "result_explanation", "Result Explanation"
        GRADING_ISSUE = "grading_issue", "Grading Issue"
        TEACHER_CONDUCT = "teacher_conduct", "Teacher Conduct"
        CLASS_TEACHER_REPORT = "class_teacher_report", "Class Teacher Report"
        ATTENDANCE_ISSUE = "attendance_issue", "Attendance Issue"
        OTHER = "other", "Other"

    class Target(models.TextChoices):
        ACADEMIC = "academic", "Academic"
        CLASS_TEACHER = "class_teacher", "Class Teacher"
        SUBJECT_TEACHER = "subject_teacher", "Subject Teacher"
        SUPPORT = "support", "Support"
        ADMIN = "admin", "Admin"

    challenge_type = models.CharField(max_length=40, choices=ChallengeType.choices)
    target = models.CharField(max_length=30, choices=Target.choices)

    assigned_staff = models.ForeignKey(
        Staff,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="academic_parent_challenge_routes_assigned",
    )

    is_active = models.BooleanField(default=True)
    priority = models.PositiveIntegerField(default=100)

    class Meta:
        ordering = ["challenge_type", "priority", "student_class", "subject", "id"]
        verbose_name = "Academic Parent Challenge Route"
        verbose_name_plural = "Academic Parent Challenge Routes"

    def __str__(self):
        parts = [self.get_challenge_type_display(), "→", self.get_target_display()]
        if self.student_class:
            parts.append(str(self.student_class))
        if self.subject:
            parts.append(str(self.subject))
        return " ".join(parts)

    def clean(self):
        self.sync_from_exam_window()
        self.sync_from_student()
        self.clean_scope_consistency()

        if self.target == self.Target.SUBJECT_TEACHER and not self.subject_id:
            raise ValidationError({"subject": "Subject teacher routing lazima liwe na somo."})

        if self.challenge_type in {
            self.ChallengeType.MARK_DISPUTE,
            self.ChallengeType.RESULT_EXPLANATION,
            self.ChallengeType.GRADING_ISSUE,
        } and self.target == self.Target.SUBJECT_TEACHER and not self.subject_id:
            raise ValidationError({"subject": "Challenge route hii inahitaji subject."})

    def save(self, *args, **kwargs):
        self.sync_from_exam_window()
        self.sync_from_student()
        self.full_clean()
        return super().save(*args, **kwargs)