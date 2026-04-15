# apps/result/utils.py
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Optional, Tuple, Iterable

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.core.exceptions import FieldError
from django.db import transaction
from django.db.models import Q
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from apps.corecode.models import (
    AcademicSession,
    AcademicTerm,
    ExamType,
    StudentClass,
    Subject,
)
from apps.staffs.models import Staff, ClassTeacherAssignment
from apps.students.models import Student, StudentTermAssignment

from .models import (
    ExamWindow,
    WindowStatus,
    GradeScale,
    ResultActivity,
    TeachingAssignment,
    StudentSubjectRegistration,
)

from apps.result.grading import grade_for_score  # noqa: F401

User = get_user_model()
PRIMARY_MAX_SCORE = Decimal("100")

__all__ = [
    "user_is_academic_master",
    "user_is_head_teacher",
    "ta_qs",
    "ta_qs_for_user",
    "ta_qs_for_user_window",
    "ta_for_user",
    "staff_for_user",
    "get_current_context",
    "get_current_window",
    "current_open_window_qs",
    "invalidate_current_window_cache",
    "grade_for_score",
    "grade_scale_for_window",
    "grade_for_score_for_window",
    "clamp_score_0_100",
    "normalize_score_to_primary",
    "user_can_edit_marks",
    "log_activity",
    "safe_reverse",
    "class_teacher_assignment_for_window_class",
    "class_teacher_staff_for_window_class",
    "user_can_fill_conduct",
    "students_for_window_and_class",
    "students_for_marks_grid",
    "student_studies_subject",
    "subjects_for_student_in_window",
    "PRIMARY_MAX_SCORE",
]


# ─────────────────────────────────────────────────────────────
# Small model util
# ─────────────────────────────────────────────────────────────
def has_field(model, name: str) -> bool:
    try:
        model._meta.get_field(name)
        return True
    except Exception:
        return False


# ─────────────────────────────────────────────────────────────
# Auth / roles
# ─────────────────────────────────────────────────────────────
def _has_staff_child(user: User, child_attr: str) -> bool:
    try:
        child = getattr(user, child_attr, None)
        return bool(child and getattr(child, "staff_id", None))
    except Exception:
        return False


def user_is_academic_master(user: User) -> bool:
    if not user or not getattr(user, "is_authenticated", False):
        return False
    if getattr(user, "is_superuser", False):
        return True

    if _has_staff_child(user, "academicuser"):
        return True
    if _has_staff_child(user, "headteacheruser"):
        return True

    try:
        if Group.objects.filter(
            user=user,
            name__iregex=r"^(academic[\s_\-]?master)$",
        ).exists():
            return True
    except Exception:
        pass

    try:
        if user.has_perm("result.moderate_results"):
            return True
    except Exception:
        pass

    return False


def user_is_head_teacher(user: User) -> bool:
    if not user or not getattr(user, "is_authenticated", False):
        return False
    if getattr(user, "is_superuser", False):
        return True

    try:
        if Group.objects.filter(
            user=user,
            name__iregex=r"^(head[\s_\-]?teacher)$",
        ).exists():
            return True
    except Exception:
        pass

    return _has_staff_child(user, "headteacheruser")


# ─────────────────────────────────────────────────────────────
# Activity log
# ─────────────────────────────────────────────────────────────
def log_activity(user: Optional[User], action: str, title: str, meta: str = "") -> None:
    try:
        ResultActivity.objects.create(
            actor=user,
            action=(action or "")[:50],
            title=(title or "")[:255],
            meta=(meta or "")[:255],
        )
    except Exception:
        pass


# ─────────────────────────────────────────────────────────────
# Current context
# ─────────────────────────────────────────────────────────────
def _first_current(model):
    for flag in ("current", "is_current"):
        try:
            obj = model.objects.filter(**{flag: True}).order_by("-id").first()
            if obj:
                return obj
        except FieldError:
            continue

    for flag in ("active", "is_active"):
        try:
            obj = model.objects.filter(**{flag: True}).order_by("-id").first()
            if obj:
                return obj
        except FieldError:
            continue

    return model.objects.order_by("-id").first()


def get_current_context():
    session = _first_current(AcademicSession)
    term = _first_current(AcademicTerm)
    exam = _first_current(ExamType)
    return session, term, exam


# ─────────────────────────────────────────────────────────────
# Current windows
# ─────────────────────────────────────────────────────────────
_CACHE_TTL = 90


def _cw_cache_key(
    session_id: Optional[int],
    term_id: Optional[int],
    exam_id: Optional[int],
) -> str:
    return f"result.current.window:{session_id or 'none'}:{term_id or 'none'}:{exam_id or 'none'}"


def _prefer_window(qs):
    open_win = qs.filter(status=WindowStatus.OPEN).order_by("-open_from", "-id").first()
    if open_win:
        return open_win

    pub_win = qs.filter(status=WindowStatus.PUBLISHED).order_by("-open_from", "-id").first()
    if pub_win:
        return pub_win

    return qs.order_by("-open_from", "-id").first()


def current_open_window_qs():
    session, term, exam = get_current_context()
    if not (session and term and exam):
        return ExamWindow.objects.none()

    return ExamWindow.objects.filter(
        session=session,
        term=term,
        exam_type=exam,
        status=WindowStatus.OPEN,
    ).order_by("-open_from", "-id")


def get_current_window(
    create: bool = False,
    user: Optional[User] = None,
) -> Optional[ExamWindow]:
    session, term, exam = get_current_context()
    if not (session and term and exam):
        return None

    key = _cw_cache_key(
        getattr(session, "id", None),
        getattr(term, "id", None),
        getattr(exam, "id", None),
    )
    cached = cache.get(key)
    if cached is not None:
        return cached

    qs = ExamWindow.objects.filter(session=session, term=term, exam_type=exam)
    win = _prefer_window(qs)

    if not win and create:
        with transaction.atomic():
            win = ExamWindow.objects.create(
                name=f"{session} • {term} • {exam}",
                session=session,
                term=term,
                exam_type=exam,
                status=WindowStatus.OPEN,
                open_from=timezone.now(),
                created_by=user,
            )

    cache.set(key, win, _CACHE_TTL)
    return win


def invalidate_current_window_cache() -> None:
    session, term, exam = get_current_context()
    key = _cw_cache_key(
        getattr(session, "id", None),
        getattr(term, "id", None),
        getattr(exam, "id", None),
    )
    cache.delete(key)


# ─────────────────────────────────────────────────────────────
# TeachingAssignment helpers
# ─────────────────────────────────────────────────────────────
def _base_ta_qs():
    qs = TeachingAssignment.objects.all()
    if has_field(TeachingAssignment, "active"):
        qs = qs.filter(active=True)
    return qs


def _staff_for_user(user: User) -> Optional[Staff]:
    if isinstance(user, Staff):
        return user

    try:
        for attr in (
            "teacheruser",
            "academicuser",
            "bursoruser",
            "secretaryuser",
            "headteacheruser",
        ):
            child = getattr(user, attr, None)
            if child and getattr(child, "staff_id", None):
                return child.staff
    except Exception:
        pass
    return None


def staff_for_user(user: Optional[User]) -> Optional[Staff]:
    if not user:
        return None
    return _staff_for_user(user)


def ta_qs():
    return _base_ta_qs()


def ta_qs_for_user(user: Optional[User]):
    if not user or not getattr(user, "is_authenticated", False):
        return TeachingAssignment.objects.none()

    qs = _base_ta_qs()

    if isinstance(user, Staff):
        if has_field(TeachingAssignment, "staff"):
            return qs.filter(staff=user)
        return qs.none()

    cond = Q()
    if has_field(TeachingAssignment, "user"):
        cond |= Q(user=user)

    staff = _staff_for_user(user)
    if staff and has_field(TeachingAssignment, "staff"):
        cond |= Q(staff=staff)

    return qs.filter(cond) if cond else qs.none()


def ta_qs_for_user_window(user: Optional[User], window: Optional[ExamWindow]):
    qs = ta_qs_for_user(user)

    if window:
        if has_field(TeachingAssignment, "session") and getattr(window, "session_id", None):
            qs = qs.filter(Q(session__isnull=True) | Q(session=window.session))
        if has_field(TeachingAssignment, "term") and getattr(window, "term_id", None):
            qs = qs.filter(Q(term__isnull=True) | Q(term=window.term))

        if getattr(window, "uses_scoped_coverage", False):
            try:
                allowed_class_ids = list(
                    window.scope_rows.values_list("student_class_id", flat=True).distinct()
                )
                allowed_subject_ids = list(
                    window.scope_rows.values_list("subject_id", flat=True).distinct()
                )
                if allowed_class_ids:
                    qs = qs.filter(student_class_id__in=allowed_class_ids)
                if allowed_subject_ids:
                    qs = qs.filter(subject_id__in=allowed_subject_ids)
            except Exception:
                pass
        elif window.subjects.exists():
            qs = qs.filter(subject__in=window.subjects.all())

    return qs


ta_for_user = ta_qs_for_user


# ─────────────────────────────────────────────────────────────
# Grading helpers
# ─────────────────────────────────────────────────────────────
def grade_scale_for_window(window: Optional[ExamWindow]) -> Optional[GradeScale]:
    if not window:
        return GradeScale.objects.filter(
            is_default=True,
            session__isnull=True,
            term__isnull=True,
        ).first()

    session = getattr(window, "session", None)
    term = getattr(window, "term", None)

    qs = GradeScale.objects.all()
    candidates = [
        {"session": session, "term": term},
        {"session": session, "term": None},
        {"session": None, "term": term},
        {"session": None, "term": None},
    ]

    for scope in candidates:
        q = qs.filter(is_default=True)

        if scope["session"] is not None:
            q = q.filter(session=scope["session"])
        else:
            q = q.filter(session__isnull=True)

        if scope["term"] is not None:
            q = q.filter(term=scope["term"])
        else:
            q = q.filter(term__isnull=True)

        obj = q.first()
        if obj:
            return obj

    return None


def grade_for_score_for_window(
    score: Decimal,
    window: Optional[ExamWindow],
) -> Tuple[str, Decimal, str]:
    scale = grade_scale_for_window(window)
    return grade_for_score(score, scale=scale)


# ─────────────────────────────────────────────────────────────
# Numbers / URLs
# ─────────────────────────────────────────────────────────────
def clamp_score_0_100(value: Optional[Decimal]) -> Optional[Decimal]:
    if value is None:
        return None

    try:
        v = Decimal(value)
    except (InvalidOperation, TypeError, ValueError):
        return None

    if v < 0:
        v = Decimal("0")
    if v > PRIMARY_MAX_SCORE:
        v = PRIMARY_MAX_SCORE

    return v.quantize(Decimal("0.01"))


def normalize_score_to_primary(
    score: Optional[Decimal],
    out_of: Optional[Decimal],
) -> Optional[Decimal]:
    if score is None:
        return None

    if out_of in (None, 0, Decimal("0")):
        return clamp_score_0_100(score)

    try:
        s = Decimal(score)
        o = Decimal(out_of)
    except (InvalidOperation, TypeError, ValueError):
        return None

    if o <= 0:
        return clamp_score_0_100(s)

    scaled = (s / o) * PRIMARY_MAX_SCORE
    return clamp_score_0_100(scaled)


def safe_reverse(viewname: str, default: str = "", **kw) -> str:
    args = kw.pop("args", None)
    url_kwargs = kw.pop("kwargs", None)
    if url_kwargs is None:
        url_kwargs = kw or None
    try:
        return reverse(viewname, args=args, kwargs=url_kwargs)
    except (NoReverseMatch, Exception):
        return default


# ─────────────────────────────────────────────────────────────
# Permissions
# ─────────────────────────────────────────────────────────────
def user_can_edit_marks(
    user: Optional[User],
    *,
    window: Optional[ExamWindow] = None,
    student_class=None,
    subject=None,
) -> bool:
    if not user or not getattr(user, "is_authenticated", False):
        return False

    if getattr(user, "is_superuser", False) or user_is_academic_master(user):
        return True

    if window and student_class is not None and subject is not None:
        try:
            if not window.covers_class_subject(student_class, subject):
                return False
        except Exception:
            pass

    qs = ta_qs_for_user(user)

    if window:
        if has_field(TeachingAssignment, "session") and getattr(window, "session_id", None):
            qs = qs.filter(Q(session__isnull=True) | Q(session=window.session))
        if has_field(TeachingAssignment, "term") and getattr(window, "term_id", None):
            qs = qs.filter(Q(term__isnull=True) | Q(term=window.term))

    if subject is not None:
        qs = qs.filter(subject=subject)

    if student_class is not None:
        class_cond = Q(student_class=student_class)
        for alt in ("klass", "classroom", "class_obj", "studentclass", "cls"):
            if has_field(TeachingAssignment, alt):
                class_cond |= Q(**{alt: student_class})
        qs = qs.filter(class_cond)

    return qs.exists()


# ─────────────────────────────────────────────────────────────
# Class teacher helpers
# We reuse staffs.ClassTeacherAssignment already in your project
# ─────────────────────────────────────────────────────────────
def class_teacher_assignment_for_window_class(
    *,
    window: Optional[ExamWindow] = None,
    student_class: Optional[StudentClass] = None,
    session: Optional[AcademicSession] = None,
    term: Optional[AcademicTerm] = None,
):
    if not student_class:
        return None

    if window:
        session = window.session
        term = window.term

    if not session or not term:
        current_session, current_term, _ = get_current_context()
        session = session or current_session
        term = term or current_term

    if not session or not term:
        return None

    try:
        return (
            ClassTeacherAssignment.objects.select_related(
                "staff",
                "student_class",
                "academic_session",
                "academic_term",
            )
            .filter(
                student_class=student_class,
                academic_session=session,
                academic_term=term,
                is_active=True,
            )
            .order_by("-updated", "-created", "id")
            .first()
        )
    except Exception:
        return None


def class_teacher_staff_for_window_class(
    *,
    window: Optional[ExamWindow] = None,
    student_class: Optional[StudentClass] = None,
    session: Optional[AcademicSession] = None,
    term: Optional[AcademicTerm] = None,
) -> Optional[Staff]:
    row = class_teacher_assignment_for_window_class(
        window=window,
        student_class=student_class,
        session=session,
        term=term,
    )
    return getattr(row, "staff", None)


def user_can_fill_conduct(
    user: Optional[User],
    *,
    window: Optional[ExamWindow] = None,
    student_class: Optional[StudentClass] = None,
) -> bool:
    if not user or not getattr(user, "is_authenticated", False):
        return False

    if getattr(user, "is_superuser", False) or user_is_academic_master(user) or user_is_head_teacher(user):
        return True

    staff = staff_for_user(user)
    if not staff or not student_class:
        return False

    ct_staff = class_teacher_staff_for_window_class(
        window=window,
        student_class=student_class,
    )
    return bool(ct_staff and ct_staff.pk == staff.pk)


# ─────────────────────────────────────────────────────────────
# Student / subject helpers
# ─────────────────────────────────────────────────────────────
def _subject_regs_qs(
    *,
    session: AcademicSession,
    student_class: StudentClass,
    subject: Subject,
):
    return StudentSubjectRegistration.objects.filter(
        session=session,
        student_class=student_class,
        subject=subject,
        active=True,
    )


def students_for_window_and_class(
    window: ExamWindow,
    student_class: StudentClass,
):
    """
    Prefer session/term-aware enrollment if available.

    IMPORTANT FIX:
    If StudentTermAssignment has no explicit class field (which is your current case),
    we still filter by student__current_class so students from other classes don't leak in.
    """
    try:
        qs = StudentTermAssignment.objects.all()

        if has_field(StudentTermAssignment, "session"):
            qs = qs.filter(session=window.session)
        elif has_field(StudentTermAssignment, "academic_session"):
            qs = qs.filter(academic_session=window.session)

        if has_field(StudentTermAssignment, "term") and getattr(window, "term_id", None):
            qs = qs.filter(term=window.term)
        elif has_field(StudentTermAssignment, "academic_term") and getattr(window, "term_id", None):
            qs = qs.filter(academic_term=window.term)

        class_filters = Q()
        class_field_found = False
        for fname in ("student_class", "klass", "classroom", "class_obj", "studentclass", "cls"):
            if has_field(StudentTermAssignment, fname):
                class_filters |= Q(**{fname: student_class})
                class_field_found = True

        if class_field_found:
            qs = qs.filter(class_filters)
        else:
            # Current project fallback
            qs = qs.filter(student__current_class=student_class)

        if has_field(StudentTermAssignment, "active"):
            qs = qs.filter(active=True)
        elif has_field(StudentTermAssignment, "status"):
            qs = qs.exclude(status__iexact="withdrawn")

        qs = qs.filter(student__current_status="active").select_related("student")
        ids = list(qs.values_list("student_id", flat=True).distinct())

        if ids:
            return Student.objects.filter(id__in=ids).order_by("firstname", "surname")
    except Exception:
        pass

    return Student.objects.filter(
        current_status="active",
        current_class=student_class,
    ).order_by("firstname", "surname")


def students_for_marks_grid(
    window: ExamWindow,
    student_class: StudentClass,
    subject: Subject,
):
    base_qs = students_for_window_and_class(window, student_class)

    try:
        if window.uses_scoped_coverage and not window.covers_class_subject(student_class, subject):
            return base_qs.none()
    except Exception:
        pass

    try:
        regs_base = _subject_regs_qs(
            session=window.session,
            student_class=student_class,
            subject=subject,
        )

        # No config => all class students study this subject
        if not regs_base.exists():
            return base_qs

        regs_for_students = regs_base.filter(student__in=base_qs)
        if not regs_for_students.exists():
            return base_qs.none()

        return base_qs.filter(id__in=regs_for_students.values("student_id"))
    except Exception:
        return base_qs


def student_studies_subject(
    *,
    student: Student,
    session: AcademicSession,
    student_class: StudentClass,
    subject: Subject,
) -> bool:
    try:
        regs_base = _subject_regs_qs(
            session=session,
            student_class=student_class,
            subject=subject,
        )

        if not regs_base.exists():
            return True

        return regs_base.filter(student=student, active=True).exists()
    except Exception:
        return True


def subjects_for_student_in_window(
    *,
    window: ExamWindow,
    student: Student,
    student_class: Optional[StudentClass] = None,
):
    """
    Subjects this student should be counted on in this window.

    This is the key helper for:
    - total score
    - average over studied subjects only
    - showing '--' for non-studied subjects in broadsheets
    """
    student_class = student_class or getattr(student, "current_class", None)
    if not student_class:
        return Subject.objects.none()

    class_subjects = window.subjects_for_class(student_class)

    allowed_ids = []
    for subj in class_subjects:
        if student_studies_subject(
            student=student,
            session=window.session,
            student_class=student_class,
            subject=subj,
        ):
            allowed_ids.append(subj.id)

    return class_subjects.filter(id__in=allowed_ids).order_by("name")