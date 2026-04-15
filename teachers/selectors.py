# apps/teachers/selectors.py
from __future__ import annotations
from collections import defaultdict
from decimal import Decimal
from typing import Dict, Iterable, List, Optional, Tuple, Type

from django.contrib.auth import get_user_model
from django.core.exceptions import FieldDoesNotExist
from django.db.models import Count, Q, QuerySet
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from apps.corecode.models import AcademicSession, AcademicTerm, ExamType, StudentClass, Subject
from apps.staffs.models import Staff
from apps.students.models import Student
from apps.result.models import (
    ExamWindow, WindowStatus,
    ResultAggregate, ResultSubjectAggregate,
    TeachingAssignment, MarkEntry, EntryStatus,
)
from apps.staffs.models import Staff, ClassTeacherAssignment
from .models import StudentClosingReport
User = get_user_model()

# ─────────────────────────────────────────────────────────────
# Numerics & tiny helpers
# ─────────────────────────────────────────────────────────────
QZERO = Decimal("0")
HUND  = Decimal("100")
D2    = Decimal("0.01")

def q2(x) -> Decimal:
    """Quantize to 2dp with defensive conversion."""
    try:
        return Decimal(x or 0).quantize(D2)
    except Exception:
        return Decimal("0.00")

def has_field(model: Type, field_name: str) -> bool:
    try:
        model._meta.get_field(field_name)
        return True
    except FieldDoesNotExist:
        return False
    except Exception:
        return False

def sex_of(stu) -> str:
    g = (getattr(stu, "gender", "") or "").strip().lower()
    if g.startswith("m"): return "M"
    if g.startswith("f"): return "F"
    return "—"

def entry_final_total(e) -> Optional[Decimal]:
    """Safely get a MarkEntry final/total numeric value across schema variants."""
    try:
        ft_attr = getattr(e, "final_total", None)
        if callable(ft_attr):
            v = ft_attr()
            return None if v is None else Decimal(v)
        if ft_attr is not None:
            return Decimal(ft_attr)
    except Exception:
        pass
    try:
        return Decimal(getattr(e, "total", None) or 0)
    except Exception:
        return None

def safe_reverse(name: str, *args, **kwargs) -> str:
    """Reverse with a forgiving fallback to teachers: namespace if missing."""
    try:
        return reverse(name, *args, **kwargs)
    except NoReverseMatch:
        if ":" not in name:
            try:
                return reverse(f"teachers:{name}", *args, **kwargs)
            except NoReverseMatch:
                pass
    return "#"

# ─────────────────────────────────────────────────────────────
# Current context helpers
# ─────────────────────────────────────────────────────────────
def get_current_context() -> Tuple[Optional[AcademicSession], Optional[AcademicTerm], Optional[ExamType], None]:
    s = AcademicSession.objects.filter(current=True).first()
    t = AcademicTerm.objects.filter(current=True).first()
    e = ExamType.objects.filter(current=True).first()
    return s, t, e, None

def current_context_window():
    """Return (session, term, exam, chosen_window) preferring a currently-open window."""
    session = AcademicSession.objects.filter(current=True).first()
    term    = AcademicTerm.objects.filter(current=True).first()
    exam    = ExamType.objects.filter(current=True).first()

    qs = ExamWindow.objects.all()
    if session: qs = qs.filter(session=session)
    if term:    qs = qs.filter(term=term)
    if exam:    qs = qs.filter(exam_type=exam)
    qs = qs.order_by("-open_from", "-created_at")

    chosen = next((w for w in qs if getattr(w, "is_open_now", False)), None)
    if not chosen:
        chosen = qs.first()
    return session, term, exam, chosen

# ─────────────────────────────────────────────────────────────
# Staff / assignment helpers (robust to schema differences)
# ─────────────────────────────────────────────────────────────
def resolve_staff_for(user: User) -> Optional[Staff]:
    """Return a Staff instance for this user, trying common relationships."""
    if not getattr(user, "is_authenticated", False):
        return None

    # Direct FK on Staff
    try:
        if has_field(Staff, "user"):
            st = Staff.objects.filter(user=user).first()
            if isinstance(st, Staff):
                return st
    except Exception:
        pass

    # Sometimes User has a .staff property
    direct = getattr(user, "staff", None)
    if isinstance(direct, Staff):
        return direct

    # Indirect profiles that wrap Staff
    for rel in ("teacheruser", "headteacheruser", "academicuser", "bursoruser", "secretaryuser"):
        obj = getattr(user, rel, None)
        if isinstance(obj, Staff):
            return obj
        st = getattr(obj, "staff", None) if obj else None
        if isinstance(st, Staff):
            return st
    return None

def display_staff_name(staff: Optional[Staff], user: User) -> str:
    """Nicely formatted display name."""
    if isinstance(staff, Staff):
        parts = [
            (getattr(staff, "firstname", "") or "").strip(),
            (getattr(staff, "middle_name", "") or "").strip(),
            (getattr(staff, "surname", "") or "").strip(),
        ]
        name = " ".join(p for p in parts if p).strip()
        if name:
            return name
        job = (getattr(staff, "job_title", "") or "").strip()
        if job:
            return job

    for attr in ("full_name", "name", "display_name"):
        v = getattr(user, attr, None)
        if v:
            v = str(v).strip()
            if v:
                return v

    gfn = getattr(user, "get_full_name", None)
    if callable(gfn):
        try:
            v = (gfn() or "").strip()
            if v:
                return v
        except Exception:
            pass

    first = (getattr(user, "first_name", "") or "").strip()
    last  = (getattr(user, "last_name", "") or "").strip()
    nm = f"{first} {last}".strip()
    if nm:
        return nm

    ufn = getattr(user, "get_username", None)
    if callable(ufn):
        try:
            v = ufn()
            if v:
                return str(v)
        except Exception:
            pass
    return getattr(user, "username", "") or str(user)

def teacher_assignments_for(user: User, *, window: ExamWindow | None = None) -> QuerySet[TeachingAssignment]:
    """
    SAFE helper that never depends on a fragile .for_user().
    Builds a Q(user=user | staff=<Staff>) filter explicitly.
    """
    base_mgr = TeachingAssignment.objects
    qs = base_mgr.active() if hasattr(base_mgr, "active") else base_mgr.all()

    filters = Q()
    # user FK path (only if field exists and points to auth user model)
    try:
        fld = TeachingAssignment._meta.get_field("user")
        if getattr(fld.remote_field, "model", None) == user.__class__:
            filters |= Q(user=user)
    except Exception:
        pass

    staff = resolve_staff_for(user)
    if isinstance(staff, Staff):
        filters |= Q(staff=staff)

    if not filters.children:
        return TeachingAssignment.objects.none()

    qs = qs.filter(filters)
    if window and hasattr(qs, "for_window"):
        qs = qs.for_window(window)
    return qs.select_related("student_class", "subject")

def my_assignments_qs(user: User) -> QuerySet[TeachingAssignment]:
    """All assignments this teacher may act on (safe filtering)."""
    return (teacher_assignments_for(user)
            .order_by("student_class__name", "subject__name"))

def entries_for_user(user: User) -> QuerySet[MarkEntry]:
    """Return MarkEntry queryset filtered for this teacher regardless of schema."""
    staff = resolve_staff_for(user)
    qs = MarkEntry.objects.all()
    # Prefer MarkEntry.teacher FK (User or Staff)
    try:
        field = MarkEntry._meta.get_field("teacher")
        remote = getattr(field.remote_field, "model", None)
        if remote == user.__class__:
            return qs.filter(teacher=user)
        if isinstance(staff, Staff) and getattr(remote, "__name__", "") == "Staff":
            return qs.filter(teacher=staff)
    except Exception:
        pass
    # Legacy staff field
    if isinstance(staff, Staff):
        try:
            MarkEntry._meta.get_field("staff")
            return qs.filter(staff=staff)
        except Exception:
            pass
    return qs.none()

def teacher_or_staff_filter_for_markentry(user: User) -> Q:
    """Build a Q() that matches MarkEntry rows belonging to this teacher across schema variants."""
    flt = Q()
    try:
        t_field = MarkEntry._meta.get_field("teacher")
        remote = getattr(t_field.remote_field, "model", None)
        if remote == get_user_model():
            flt |= Q(teacher=user)
        else:
            staff = resolve_staff_for(user)
            if staff and getattr(remote, "__name__", "") == "Staff":
                flt |= Q(teacher=staff)
    except Exception:
        pass

    # Legacy staff field
    try:
        MarkEntry._meta.get_field("staff")
        staff = resolve_staff_for(user)
        if staff:
            flt |= Q(staff=staff)
    except Exception:
        pass
    return flt

def rejected_entries_qs(user: User) -> QuerySet[MarkEntry]:
    """MarkEntry queryset with REJECTED status scoped to the current teacher."""
    base = MarkEntry.objects.filter(status=EntryStatus.REJECTED)
    flt = teacher_or_staff_filter_for_markentry(user)
    if not flt.children:
        return MarkEntry.objects.none()
    return base.filter(flt)

def relevant_published_windows(user: User) -> QuerySet[ExamWindow]:
    """Published windows that intersect the teacher’s classes."""
    my_class_ids = list(my_assignments_qs(user).values_list("student_class_id", flat=True).distinct())
    if not my_class_ids:
        return ExamWindow.objects.none()
    return (ExamWindow.objects.filter(status=WindowStatus.PUBLISHED)
            .filter(Q(classes__in=my_class_ids) | Q(classes__isnull=True))
            .distinct()
            .order_by("-open_from", "-created_at"))

def staff_image_field_name() -> Optional[str]:
    """Discover the image field on Staff model across schema variants."""
    for name in ["passport_photo", "profile_picture", "photo", "avatar", "image", "passport", "picture", "pic"]:
        if has_field(Staff, name):
            return name
    return None



# ─────────────────────────────────────────────────────────────
# Class teacher helpers
# ─────────────────────────────────────────────────────────────
def get_current_session_term() -> Tuple[Optional[AcademicSession], Optional[AcademicTerm]]:
    session = AcademicSession.objects.filter(current=True).first()
    term = AcademicTerm.objects.filter(current=True).first()
    return session, term


def class_teacher_assignments_for(
    user: User,
    *,
    session: AcademicSession | None = None,
    term: AcademicTerm | None = None,
    active_only: bool = True,
) -> QuerySet[ClassTeacherAssignment]:
    staff = resolve_staff_for(user)
    if not staff:
        return ClassTeacherAssignment.objects.none()

    qs = ClassTeacherAssignment.objects.select_related(
        "staff",
        "student_class",
        "academic_session",
        "academic_term",
    ).filter(staff=staff)

    if active_only:
        qs = qs.filter(is_active=True)

    if session:
        qs = qs.filter(academic_session=session)
    if term:
        qs = qs.filter(academic_term=term)

    return qs.order_by("student_class__name", "staff__surname", "staff__firstname")


def class_teacher_classes_for(
    user: User,
    *,
    session: AcademicSession | None = None,
    term: AcademicTerm | None = None,
    active_only: bool = True,
) -> QuerySet[StudentClass]:
    qs = class_teacher_assignments_for(
        user,
        session=session,
        term=term,
        active_only=active_only,
    )
    class_ids = qs.values_list("student_class_id", flat=True).distinct()
    return StudentClass.objects.filter(id__in=class_ids).order_by("name")


def class_teacher_assignment_for(
    user: User,
    student_class: StudentClass,
    *,
    session: AcademicSession | None = None,
    term: AcademicTerm | None = None,
    active_only: bool = True,
) -> Optional[ClassTeacherAssignment]:
    if not student_class:
        return None
    return (
        class_teacher_assignments_for(
            user,
            session=session,
            term=term,
            active_only=active_only,
        )
        .filter(student_class=student_class)
        .first()
    )


def user_is_class_teacher(
    user: User,
    *,
    student_class: StudentClass | None = None,
    session: AcademicSession | None = None,
    term: AcademicTerm | None = None,
    active_only: bool = True,
) -> bool:
    if getattr(user, "is_superuser", False):
        return True

    qs = class_teacher_assignments_for(
        user,
        session=session,
        term=term,
        active_only=active_only,
    )
    if student_class is not None:
        qs = qs.filter(student_class=student_class)
    return qs.exists()


def students_for_class_teacher(
    user: User,
    *,
    student_class: StudentClass | None = None,
    session: AcademicSession | None = None,
    term: AcademicTerm | None = None,
) -> QuerySet[Student]:
    class_ids = list(
        class_teacher_classes_for(
            user,
            session=session,
            term=term,
        ).values_list("id", flat=True)
    )

    if student_class is not None:
        if student_class.id not in class_ids:
            return Student.objects.none()
        class_ids = [student_class.id]

    qs = Student.objects.filter(current_class_id__in=class_ids)

    if has_field(Student, "current_status"):
        qs = qs.filter(current_status="active")

    order_fields = [
        f
        for f in ["surname", "last_name", "firstname", "first_name", "middle_name"]
        if has_field(Student, f)
    ] or ["id"]

    return qs.order_by(*order_fields)


def class_teacher_reports_qs(
    user: User,
    *,
    session: AcademicSession | None = None,
    term: AcademicTerm | None = None,
) -> QuerySet[StudentClosingReport]:
    class_ids = class_teacher_classes_for(
        user,
        session=session,
        term=term,
    ).values_list("id", flat=True)

    qs = StudentClosingReport.objects.select_related(
        "student",
        "student_class",
        "class_teacher",
        "academic_session",
        "academic_term",
        "exam_window",
    ).filter(student_class_id__in=class_ids)

    if session:
        qs = qs.filter(academic_session=session)
    if term:
        qs = qs.filter(academic_term=term)

    return qs.order_by(
        "student_class__name",
        "student__surname",
        "student__firstname",
        "student_id",
    )


def current_report_window(
    *,
    session: AcademicSession | None = None,
    term: AcademicTerm | None = None,
    student_class: StudentClass | None = None,
) -> Optional[ExamWindow]:
    session = session or AcademicSession.objects.filter(current=True).first()
    term = term or AcademicTerm.objects.filter(current=True).first()

    qs = ExamWindow.objects.all()
    if session:
        qs = qs.filter(session=session)
    if term:
        qs = qs.filter(term=term)

    qs = qs.order_by("-open_from", "-created_at", "-id")

    for w in qs:
        if student_class is None:
            return w
        if not w.classes.exists() or w.classes.filter(id=student_class.id).exists():
            return w

    return None


def student_result_snapshot(
    student: Student,
    *,
    session: AcademicSession | None = None,
    term: AcademicTerm | None = None,
    window: ExamWindow | None = None,
) -> dict:
    aggs = ResultAggregate.objects.select_related(
        "window",
        "student",
        "student__current_class",
    ).filter(student=student)

    if window is not None:
        aggs = aggs.filter(window=window)
    else:
        if session is not None:
            aggs = aggs.filter(window__session=session)
        if term is not None:
            aggs = aggs.filter(window__term=term)

    aggs = aggs.order_by("-window__open_from", "-window__created_at", "-id")
    agg = aggs.first()

    if not agg:
        return {
            "aggregate": None,
            "window": window,
            "total": q2(0),
            "average": q2(0),
            "letter": "",
            "position": None,
            "class_size": 0,
            "remark": "",
            "subjects": [],
        }

    subject_rows = list(
        ResultSubjectAggregate.objects.filter(aggregate=agg)
        .select_related("subject")
        .order_by("subject__name")
    )

    total = getattr(agg, "total_score", None)
    if total is None:
        total = sum((Decimal(row.total or 0) for row in subject_rows), Decimal("0"))

    average = getattr(agg, "overall_average", None)
    if average is None:
        average = (
            Decimal(total or 0) / Decimal(len(subject_rows))
            if subject_rows
            else Decimal("0")
        )

    student_class = getattr(student, "current_class", None)
    class_size = 0
    if student_class:
        class_size = ResultAggregate.objects.filter(
            window=agg.window,
            student__current_class=student_class,
        ).count()

    rows = []
    for row in subject_rows:
        rows.append(
            {
                "subject": row.subject,
                "score": q2(row.total or 0),
                "letter": (row.letter or "").upper(),
                "points": q2(getattr(row, "points", 0) or 0),
            }
        )

    return {
        "aggregate": agg,
        "window": agg.window,
        "total": q2(total),
        "average": q2(average),
        "letter": (agg.final_letter or "").upper(),
        "position": agg.position_in_class,
        "class_size": class_size,
        "remark": (agg.remarks or "").strip(),
        "subjects": rows,
    }