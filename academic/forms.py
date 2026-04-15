from __future__ import annotations

from django import forms
from django.core.exceptions import ValidationError

from apps.staffs.models import Staff
from apps.students.models import Student

try:
    from apps.corecode.models import AcademicSession, AcademicTerm, ExamType, Subject, StudentClass
except Exception:  # pragma: no cover
    AcademicSession = None
    AcademicTerm = None
    ExamType = None
    Subject = None
    StudentClass = None

try:
    from apps.result.models import ExamWindow
except Exception:  # pragma: no cover
    ExamWindow = None

try:
    from accounts.models import ParentUser
except Exception:  # pragma: no cover
    ParentUser = None

from .models import (
    AcademicAnswer,
    AcademicParentAnnouncement,
    AcademicParentChallengeRoute,
    AcademicParentCommunicationRule,
    AcademicParentForum,
)


# ============================================================
# SMALL HELPERS
# ============================================================

def _trim(value) -> str:
    return (value or "").strip()


def _append_css(field: forms.Field, css_class: str) -> None:
    current = field.widget.attrs.get("class", "")
    field.widget.attrs["class"] = f"{current} {css_class}".strip()


def _safe_ordered_queryset(model, *order_fields):
    if model is None:
        return None
    try:
        return model.objects.all().order_by(*order_fields)
    except Exception:
        try:
            return model.objects.all()
        except Exception:
            return None


def _validate_optional_file(uploaded, *, allowed_exts: set[str], max_mb: int, label: str):
    if not uploaded:
        return uploaded

    name = getattr(uploaded, "name", "") or ""
    ext = name.lower().rsplit(".", 1)[-1] if "." in name else ""

    if ext not in allowed_exts:
        raise ValidationError(
            f"{label} lazima iwe ya aina hizi: {', '.join(sorted(allowed_exts))}."
        )

    size_bytes = getattr(uploaded, "size", 0) or 0
    max_bytes = max_mb * 1024 * 1024
    if size_bytes > max_bytes:
        raise ValidationError(f"{label} limezidi ukubwa. Max ni {max_mb}MB.")

    return uploaded


# ============================================================
# BASE MIXINS
# ============================================================

class StyledFormMixin:
    input_class = "form-control"
    select_class = "form-select"
    checkbox_class = "form-check-input"
    textarea_class = "form-control"
    file_class = "form-control"

    def _decorate_fields(self):
        for field in self.fields.values():
            widget = field.widget

            if isinstance(widget, forms.HiddenInput):
                continue

            if isinstance(widget, (forms.Select, forms.SelectMultiple)):
                _append_css(field, self.select_class)
            elif isinstance(widget, forms.CheckboxInput):
                _append_css(field, self.checkbox_class)
            elif isinstance(widget, forms.ClearableFileInput):
                _append_css(field, self.file_class)
            elif isinstance(widget, forms.Textarea):
                _append_css(field, self.textarea_class)
            else:
                _append_css(field, self.input_class)


class BaseStyledForm(StyledFormMixin, forms.Form):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._decorate_fields()


class BaseStyledModelForm(StyledFormMixin, forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._decorate_fields()


# ============================================================
# SHARED SCOPE MIXIN
# ============================================================

class AcademicScopedFormMixin:
    def _bind_scope_fields(self):
        if "student_class" in self.fields and StudentClass is not None:
            qs = _safe_ordered_queryset(StudentClass, "name")
            if qs is not None:
                self.fields["student_class"].queryset = qs
                self.fields["student_class"].required = False
                self.fields["student_class"].empty_label = "---------"

        if "subject" in self.fields and Subject is not None:
            qs = _safe_ordered_queryset(Subject, "name")
            if qs is not None:
                self.fields["subject"].queryset = qs
                self.fields["subject"].required = False
                self.fields["subject"].empty_label = "---------"

        if "session" in self.fields and AcademicSession is not None:
            qs = _safe_ordered_queryset(AcademicSession, "-id")
            if qs is not None:
                self.fields["session"].queryset = qs
                self.fields["session"].required = False
                self.fields["session"].empty_label = "---------"

        if "term" in self.fields and AcademicTerm is not None:
            qs = _safe_ordered_queryset(AcademicTerm, "-id")
            if qs is not None:
                self.fields["term"].queryset = qs
                self.fields["term"].required = False
                self.fields["term"].empty_label = "---------"

        if "exam" in self.fields and ExamType is not None:
            qs = _safe_ordered_queryset(ExamType, "-id")
            if qs is not None:
                self.fields["exam"].queryset = qs
                self.fields["exam"].required = False
                self.fields["exam"].empty_label = "---------"

        if "exam_window" in self.fields and ExamWindow is not None:
            qs = _safe_ordered_queryset(ExamWindow, "-id")
            if qs is not None:
                self.fields["exam_window"].queryset = qs
                self.fields["exam_window"].required = False
                self.fields["exam_window"].empty_label = "---------"

        if "student" in self.fields:
            self.fields["student"].queryset = Student.objects.all().order_by("id")
            self.fields["student"].required = False
            self.fields["student"].empty_label = "---------"

        if "moderated_by" in self.fields:
            self.fields["moderated_by"].queryset = Staff.objects.all().order_by("firstname", "surname", "id")
            self.fields["moderated_by"].required = False
            self.fields["moderated_by"].empty_label = "---------"

        if "assigned_staff" in self.fields:
            self.fields["assigned_staff"].queryset = Staff.objects.all().order_by("firstname", "surname", "id")
            self.fields["assigned_staff"].required = False
            self.fields["assigned_staff"].empty_label = "---------"

        if "target_parent" in self.fields and ParentUser is not None:
            self.fields["target_parent"].queryset = ParentUser.objects.all().order_by("id")
            self.fields["target_parent"].required = False
            self.fields["target_parent"].empty_label = "---------"

    def _validate_exam_window_scope(self, cleaned):
        exam_window = cleaned.get("exam_window")
        session = cleaned.get("session")
        term = cleaned.get("term")
        exam = cleaned.get("exam")

        if not exam_window:
            return

        if session and getattr(exam_window, "session_id", None) != session.id:
            self.add_error("exam_window", "Exam window haifanani na session uliyochagua.")

        if term and getattr(exam_window, "term_id", None) != term.id:
            self.add_error("exam_window", "Exam window haifanani na term uliyochagua.")

        exam_type_id = getattr(exam_window, "exam_type_id", None)
        if exam and exam_type_id != exam.id:
            self.add_error("exam_window", "Exam window haifanani na exam uliyochagua.")

    def _validate_subject_vs_class(self, cleaned):
        student_class = cleaned.get("student_class")
        subject = cleaned.get("subject")

        if not student_class or not subject:
            return

        class_subjects = getattr(student_class, "subjects", None)
        if hasattr(class_subjects, "filter"):
            try:
                if not class_subjects.filter(pk=subject.pk).exists():
                    self.add_error("subject", "Somo hili halihusiani na darasa lililochaguliwa.")
            except Exception:
                pass

    def _validate_student_vs_class(self, cleaned):
        student = cleaned.get("student")
        student_class = cleaned.get("student_class")

        if not student or not student_class:
            return

        current_class = getattr(student, "current_class", None)
        if current_class and getattr(current_class, "pk", None) != student_class.pk:
            self.add_error("student_class", "Darasa halilingani na mwanafunzi aliyochaguliwa.")


# ============================================================
# ACADEMIC ANSWER FORM
# ============================================================

class AcademicAnswerForm(AcademicScopedFormMixin, BaseStyledModelForm):
    class Meta:
        model = AcademicAnswer
        fields = [
            "session",
            "term",
            "exam",
            "student",
            "answer",
            "audio_answer",
            "mark_comment",
        ]
        widgets = {
            "answer": forms.Textarea(
                attrs={
                    "rows": 4,
                    "placeholder": "Andika jibu au maelezo kwa mzazi hapa...",
                }
            ),
        }
        labels = {
            "session": "Session",
            "term": "Term",
            "exam": "Exam",
            "student": "Mwanafunzi",
            "answer": "Jibu / Maelezo",
            "audio_answer": "Audio jibu",
            "mark_comment": "Weka alama ya kushughulikiwa",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._bind_scope_fields()

    def clean_answer(self):
        return _trim(self.cleaned_data.get("answer"))

    def clean_audio_answer(self):
        return _validate_optional_file(
            self.cleaned_data.get("audio_answer"),
            allowed_exts={"mp3", "wav", "m4a", "ogg", "aac"},
            max_mb=15,
            label="Audio",
        )

    def clean(self):
        cleaned = super().clean()
        answer = cleaned.get("answer")
        audio = cleaned.get("audio_answer")

        if not answer and not audio:
            raise ValidationError("Weka maandishi au audio angalau moja.")

        return cleaned


# ============================================================
# FORUM FORM
# ============================================================

class AcademicForumForm(AcademicScopedFormMixin, BaseStyledModelForm):
    class Meta:
        model = AcademicParentForum
        fields = [
            "title",
            "description",
            "forum_type",
            "student_class",
            "subject",
            "session",
            "term",
            "exam_window",
            "student",
            "moderated_by",
            "allow_parent_topics",
            "allow_parent_replies",
            "allow_teacher_reply",
            "is_active",
            "is_archived",
        ]
        widgets = {
            "title": forms.TextInput(
                attrs={
                    "placeholder": "Mfano: Forum ya Wazazi wa Darasa la Saba",
                    "maxlength": "255",
                    "autocomplete": "off",
                }
            ),
            "description": forms.Textarea(
                attrs={
                    "rows": 5,
                    "placeholder": "Eleza kusudi la forum hii, aina ya mijadala inayotarajiwa, na maelekezo mafupi kwa wazazi...",
                }
            ),
        }
        labels = {
            "title": "Forum Title",
            "description": "Description",
            "forum_type": "Forum Type",
            "student_class": "Student Class",
            "subject": "Subject",
            "session": "Session",
            "term": "Term",
            "exam_window": "Exam Window",
            "student": "Student",
            "moderated_by": "Moderator",
            "allow_parent_topics": "Allow parent topics",
            "allow_parent_replies": "Allow parent replies",
            "allow_teacher_reply": "Allow teacher replies",
            "is_active": "Active forum",
            "is_archived": "Archived",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._bind_scope_fields()

        self.fields["title"].required = True
        self.fields["description"].required = False

        self.fields["title"].error_messages = {
            "required": "Forum title inahitajika.",
        }

    def clean_title(self):
        value = _trim(self.cleaned_data.get("title"))
        if not value:
            raise ValidationError("Forum title inahitajika.")
        return value

    def clean_description(self):
        return _trim(self.cleaned_data.get("description"))

    def clean(self):
        cleaned = super().clean()

        self._validate_exam_window_scope(cleaned)
        self._validate_subject_vs_class(cleaned)
        self._validate_student_vs_class(cleaned)

        forum_type = cleaned.get("forum_type")
        subject = cleaned.get("subject")
        student = cleaned.get("student")
        student_class = cleaned.get("student_class")

        if forum_type == AcademicParentForum.ForumType.SUBJECT and not subject:
            self.add_error("subject", "Subject forum lazima iwe na somo.")

        if student and not student_class:
            current_class = getattr(student, "current_class", None)
            if current_class is None:
                self.add_error("student_class", "Student forum inahitaji darasa la mwanafunzi.")

        return cleaned

    def save(self, *, created_by=None, commit=True):
        forum = super().save(commit=False)
        if created_by is not None and hasattr(forum, "created_by"):
            forum.created_by = created_by

        if commit:
            forum.save()
            if hasattr(self, "save_m2m"):
                self.save_m2m()

        return forum


# ============================================================
# ANNOUNCEMENT FORM
# ============================================================

class AcademicParentAnnouncementForm(AcademicScopedFormMixin, BaseStyledModelForm):
    class Meta:
        model = AcademicParentAnnouncement
        fields = [
            "title",
            "body",
            "attachment",
            "scope_type",
            "student_class",
            "subject",
            "session",
            "term",
            "exam",
            "exam_window",
            "student",
            "target_parent",
            "pinned",
            "is_active",
            "publish_from",
            "publish_to",
        ]
        widgets = {
            "title": forms.TextInput(attrs={"placeholder": "Kichwa cha tangazo"}),
            "body": forms.Textarea(
                attrs={"rows": 5, "placeholder": "Andika tangazo hapa..."}
            ),
            "publish_from": forms.DateTimeInput(attrs={"type": "datetime-local"}),
            "publish_to": forms.DateTimeInput(attrs={"type": "datetime-local"}),
        }
        labels = {
            "title": "Kichwa",
            "body": "Maudhui",
            "attachment": "Attachment",
            "scope_type": "Walengwa",
            "student_class": "Darasa",
            "subject": "Somo",
            "session": "Session",
            "term": "Term",
            "exam": "Exam",
            "exam_window": "Exam Window",
            "student": "Mwanafunzi",
            "target_parent": "Mzazi maalum",
            "pinned": "Libaki juu",
            "is_active": "Liwe active",
            "publish_from": "Tangazo lianze",
            "publish_to": "Tangazo liishe",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._bind_scope_fields()

    def clean_title(self):
        value = _trim(self.cleaned_data.get("title"))
        if not value:
            raise ValidationError("Kichwa cha tangazo kinahitajika.")
        return value

    def clean_body(self):
        value = _trim(self.cleaned_data.get("body"))
        if not value:
            raise ValidationError("Body ya tangazo inahitajika.")
        return value

    def clean_attachment(self):
        uploaded = self.cleaned_data.get("attachment")
        if not uploaded:
            return uploaded
        return _validate_optional_file(
            uploaded,
            allowed_exts={"pdf", "jpg", "jpeg", "png", "webp", "gif", "doc", "docx"},
            max_mb=20,
            label="Attachment",
        )

    def clean(self):
        cleaned = super().clean()

        self._validate_exam_window_scope(cleaned)
        self._validate_subject_vs_class(cleaned)
        self._validate_student_vs_class(cleaned)

        publish_from = cleaned.get("publish_from")
        publish_to = cleaned.get("publish_to")
        scope_type = cleaned.get("scope_type")
        student_class = cleaned.get("student_class")
        subject = cleaned.get("subject")
        student = cleaned.get("student")
        target_parent = cleaned.get("target_parent")

        if publish_from and publish_to and publish_to < publish_from:
            self.add_error("publish_to", "Publish to haiwezi kuwa kabla ya publish from.")

        scope_enum = AcademicParentAnnouncement.ScopeType

        if scope_type == scope_enum.CLASS and not student_class:
            self.add_error("student_class", "Tangazo la class lazima lichague darasa.")

        if scope_type == scope_enum.SUBJECT_CLASS:
            if not student_class:
                self.add_error("student_class", "Tangazo la subject_class lazima lichague darasa.")
            if not subject:
                self.add_error("subject", "Tangazo la subject_class lazima lichague somo.")

        if scope_type == scope_enum.SINGLE_STUDENT_PARENT and not student:
            self.add_error("student", "Tangazo la single_student_parent lazima lichague mwanafunzi.")

        if scope_type == scope_enum.SINGLE_PARENT and not target_parent:
            self.add_error("target_parent", "Tangazo la single_parent lazima lichague mzazi.")

        return cleaned

    def save(self, *, posted_by=None, commit=True):
        announcement = super().save(commit=False)
        if posted_by is not None and hasattr(announcement, "posted_by"):
            announcement.posted_by = posted_by

        if commit:
            announcement.save()
            if hasattr(self, "save_m2m"):
                self.save_m2m()

        return announcement


# ============================================================
# COMMUNICATION RULE FORM
# ============================================================

class AcademicParentCommunicationRuleForm(AcademicScopedFormMixin, BaseStyledModelForm):
    class Meta:
        model = AcademicParentCommunicationRule
        fields = [
            "name",
            "student_class",
            "subject",
            "session",
            "term",
            "exam",
            "exam_window",
            "student",
            "target",
            "allow_chat",
            "allow_challenge",
            "allow_forum_post",
            "assigned_staff",
            "is_active",
            "priority",
        ]
        widgets = {
            "name": forms.TextInput(
                attrs={"placeholder": "Mfano: Grade 7 Maths parent route"}
            ),
        }
        labels = {
            "name": "Jina la rule",
            "student_class": "Darasa",
            "subject": "Somo",
            "session": "Session",
            "term": "Term",
            "exam": "Exam",
            "exam_window": "Exam window",
            "student": "Student",
            "target": "Message iende kwa nani",
            "allow_chat": "Ruhusu chat",
            "allow_challenge": "Ruhusu challenge",
            "allow_forum_post": "Ruhusu forum post",
            "assigned_staff": "Staff anayepokea",
            "is_active": "Rule iwe active",
            "priority": "Priority",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._bind_scope_fields()

    def clean_name(self):
        return _trim(self.cleaned_data.get("name"))

    def clean(self):
        cleaned = super().clean()

        self._validate_exam_window_scope(cleaned)
        self._validate_subject_vs_class(cleaned)
        self._validate_student_vs_class(cleaned)

        target = cleaned.get("target")
        subject = cleaned.get("subject")

        subject_teacher_value = getattr(
            AcademicParentCommunicationRule.Target,
            "SUBJECT_TEACHER",
            "subject_teacher",
        )

        if target == subject_teacher_value and not subject:
            self.add_error("subject", "Subject teacher rule lazima liwe na somo.")

        if not any(
            [
                cleaned.get("allow_chat"),
                cleaned.get("allow_challenge"),
                cleaned.get("allow_forum_post"),
            ]
        ):
            raise ValidationError("Angalau option moja iruhusiwe kwenye rule hii.")

        return cleaned


# ============================================================
# CHALLENGE ROUTING FORM
# ============================================================

class AcademicParentChallengeRouteForm(AcademicScopedFormMixin, BaseStyledModelForm):
    class Meta:
        model = AcademicParentChallengeRoute
        fields = [
            "challenge_type",
            "student_class",
            "subject",
            "session",
            "term",
            "exam",
            "exam_window",
            "student",
            "target",
            "assigned_staff",
            "is_active",
            "priority",
        ]
        labels = {
            "challenge_type": "Challenge Type",
            "student_class": "Darasa",
            "subject": "Somo",
            "session": "Session",
            "term": "Term",
            "exam": "Exam",
            "exam_window": "Exam Window",
            "student": "Student",
            "target": "Target",
            "assigned_staff": "Assigned Staff",
            "is_active": "Active",
            "priority": "Priority",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._bind_scope_fields()

    def clean(self):
        cleaned = super().clean()

        self._validate_exam_window_scope(cleaned)
        self._validate_subject_vs_class(cleaned)
        self._validate_student_vs_class(cleaned)

        target = cleaned.get("target")
        subject = cleaned.get("subject")
        challenge_type = cleaned.get("challenge_type")

        subject_teacher_value = getattr(
            AcademicParentChallengeRoute.Target,
            "SUBJECT_TEACHER",
            "subject_teacher",
        )

        if target == subject_teacher_value and not subject:
            self.add_error("subject", "Subject teacher routing lazima liwe na somo.")

        sensitive_types = {
            getattr(AcademicParentChallengeRoute.ChallengeType, "MARK_DISPUTE", "mark_dispute"),
            getattr(AcademicParentChallengeRoute.ChallengeType, "RESULT_EXPLANATION", "result_explanation"),
            getattr(AcademicParentChallengeRoute.ChallengeType, "GRADING_ISSUE", "grading_issue"),
        }

        if challenge_type in sensitive_types and target == subject_teacher_value and not subject:
            self.add_error("subject", "Challenge route hii inahitaji subject.")

        return cleaned


# ============================================================
# FILTER / SEARCH FORMS
# ============================================================

class AcademicForumFilterForm(BaseStyledForm):
    forum = forms.ModelChoiceField(
        queryset=AcademicParentForum.objects.none(),
        required=False,
        label="Forum",
    )
    q = forms.CharField(required=False, label="Search")
    is_active = forms.NullBooleanField(required=False, label="Active")

    def __init__(self, *args, **kwargs):
        forum_qs = kwargs.pop("forum_qs", None)
        super().__init__(*args, **kwargs)

        self.fields["forum"].queryset = forum_qs or AcademicParentForum.objects.all().order_by("title")
        self.fields["forum"].empty_label = "---------"
        self.fields["q"].widget.attrs.update(
            {"placeholder": "Search forum kwa jina au description..."}
        )

    def clean_q(self):
        return _trim(self.cleaned_data.get("q"))


class AcademicAnnouncementFilterForm(BaseStyledForm):
    q = forms.CharField(required=False, label="Search")
    scope_type = forms.ChoiceField(
        required=False,
        label="Scope",
        choices=[("", "---------")] + list(AcademicParentAnnouncement.ScopeType.choices),
    )
    is_active = forms.NullBooleanField(required=False, label="Active")

    def clean_q(self):
        return _trim(self.cleaned_data.get("q"))