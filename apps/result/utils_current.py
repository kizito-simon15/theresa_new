# apps/result/utils_current.py
from __future__ import annotations

from typing import Optional, Tuple

from django.core.cache import cache
from django.core.exceptions import FieldError
from django.utils import timezone

from apps.corecode.models import AcademicSession, AcademicTerm, ExamType, StudentClass, Subject
from apps.students.models import Student
from .models import ExamWindow, WindowStatus, ResultAggregate

__all__ = [
    "get_current_session_term",
    "latest_published_window_for",
    "student_latest_aggregate_for_examtype",
    "current_school_term_dates",
]

# ─────────────────────────────────────────────────────────────
# Small helpers
# ─────────────────────────────────────────────────────────────
_CACHE_TTL = 60  # seconds (tiny, just to smooth repeated calls)


def _has_field(model, name: str) -> bool:
    try:
        model._meta.get_field(name)
        return True
    except Exception:
        return False


# ─────────────────────────────────────────────────────────────
# “Current” session & term (defensive: flags or dates)
# ─────────────────────────────────────────────────────────────
def get_current_session_term() -> Tuple[Optional[AcademicSession], Optional[AcademicTerm]]:
    """
    Resolve the *current* academic session and term.
    Strategy:
      1) Prefer records where is_current=True if your models have it.
      2) Else prefer those whose (start_date..end_date) wraps today.
      3) Else fallback to the latest by start_date, then id.
    """
    cache_key = "result:current:session-term"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    today = timezone.now().date()

    # --- session
    session: Optional[AcademicSession] = None
    if _has_field(AcademicSession, "is_current"):
        session = AcademicSession.objects.filter(is_current=True).order_by("-id").first()

    if not session and _has_field(AcademicSession, "start_date") and _has_field(AcademicSession, "end_date"):
        session = (
            AcademicSession.objects.filter(start_date__lte=today, end_date__gte=today)
            .order_by("-start_date", "-id")
            .first()
        )

    if not session:
        if _has_field(AcademicSession, "start_date"):
            session = AcademicSession.objects.order_by("-start_date", "-id").first()
        else:
            session = AcademicSession.objects.order_by("-id").first()

    # --- term (scoped to session if possible)
    term: Optional[AcademicTerm] = None
    if session and _has_field(AcademicTerm, "is_current"):
        try:
            term = (
                AcademicTerm.objects.filter(session=session, is_current=True)
                .order_by("-id")
                .first()
            )
        except FieldError:
            # Some schemas don’t have a FK to session on terms
            term = AcademicTerm.objects.filter(is_current=True).order_by("-id").first()

    if not term and _has_field(AcademicTerm, "start_date") and _has_field(AcademicTerm, "end_date"):
        try:
            qs = AcademicTerm.objects.filter(start_date__lte=today, end_date__gte=today)
            if session and _has_field(AcademicTerm, "session"):
                qs = qs.filter(session=session)
            term = qs.order_by("-start_date", "-id").first()
        except FieldError:
            term = (
                AcademicTerm.objects.filter(start_date__lte=today, end_date__gte=today)
                .order_by("-start_date", "-id")
                .first()
            )

    if not term:
        try:
            qs = AcademicTerm.objects.all()
            if session and _has_field(AcademicTerm, "session"):
                qs = qs.filter(session=session)
            if _has_field(AcademicTerm, "start_date"):
                term = qs.order_by("-start_date", "-id").first()
            else:
                term = qs.order_by("-id").first()
        except FieldError:
            term = AcademicTerm.objects.order_by("-id").first()

    out = (session, term)
    cache.set(cache_key, out, _CACHE_TTL)
    return out


# ─────────────────────────────────────────────────────────────
# Latest PUBLISHED window for a given Exam Type (with coverage)
# ─────────────────────────────────────────────────────────────
def latest_published_window_for(
    exam_type: ExamType,
    session: Optional[AcademicSession] = None,
    term: Optional[AcademicTerm] = None,
    sclass: Optional[StudentClass] = None,
    subject: Optional[Subject] = None,
) -> Optional[ExamWindow]:
    """
    Returns the *latest published* ExamWindow for exam_type, optionally scoped to
    session/term and covering the given class/subject.
    Uses ExamWindow.covers_class/subject to stay schedule-agnostic.
    """
    if not exam_type:
        return None

    cache_key = f"result:latest-pub:{getattr(exam_type, 'id', '∅')}:{getattr(session,'id','∅')}:{getattr(term,'id','∅')}:{getattr(sclass,'id','∅')}:{getattr(subject,'id','∅')}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    qs = ExamWindow.objects.filter(exam_type=exam_type, status=WindowStatus.PUBLISHED)
    if session:
        qs = qs.filter(session=session)
    if term:
        qs = qs.filter(term=term)

    # newest first by chronology then id
    qs = qs.order_by("-open_from", "-created_at", "-id")

    if sclass is None and subject is None:
        win = qs.first()
        cache.set(cache_key, win, _CACHE_TTL)
        return win

    for w in qs:
        ok = True
        if sclass and not w.covers_class(sclass):
            ok = False
        if subject and not w.covers_subject(subject):
            ok = False
        if ok:
            cache.set(cache_key, w, _CACHE_TTL)
            return w

    cache.set(cache_key, None, _CACHE_TTL)
    return None


# ─────────────────────────────────────────────────────────────
# Student’s latest published aggregate for an Exam Type
# ─────────────────────────────────────────────────────────────
def student_latest_aggregate_for_examtype(
    student: Student,
    exam_type: ExamType,
    session: Optional[AcademicSession] = None,
    term: Optional[AcademicTerm] = None,
) -> Optional[ResultAggregate]:
    """
    Picks the newest published window for the exam_type (within the given
    session/term if provided), and returns that student's ResultAggregate.
    """
    if not (student and exam_type):
        return None

    sclass = getattr(student, "current_class", None)
    window = latest_published_window_for(exam_type, session, term, sclass=sclass)
    if not window:
        return None

    return (
        ResultAggregate.objects
        .select_related("window", "student")
        .filter(window=window, student=student)
        .first()
    )


# ─────────────────────────────────────────────────────────────
# Current SchoolTermDates (global calendar fallback)
# ─────────────────────────────────────────────────────────────
from .models_calendar import SchoolTermDates  # noqa: E402  (local import to keep edges small)

def current_school_term_dates(
    session: Optional[AcademicSession] = None,
    term: Optional[AcademicTerm] = None,
) -> Optional[SchoolTermDates]:
    """
    Returns the most recent active SchoolTermDates row for the given (or current) session/term.
    """
    if not (session and term):
        session, term = get_current_session_term()
    if not (session and term):
        return None
    return (
        SchoolTermDates.objects
        .filter(session=session, term=term, active=True)
        .order_by("-updated_at", "-id")
        .first()
    )
