from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal as D, ROUND_HALF_UP, InvalidOperation
from typing import Any, Dict, Iterable, List, Optional, Tuple
import json
import logging
import re

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.core.exceptions import FieldDoesNotExist
from django.db import transaction
from django.db.models import Avg, Count, Q, Sum, Value, DecimalField
from django.db.models.functions import Coalesce
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import NoReverseMatch, reverse, reverse_lazy
from django.utils import timezone
from django.utils.timesince import timesince
from django.views import View
from django.views.generic import (
    CreateView,
    UpdateView,
    ListView,
    DetailView,
    FormView,
    TemplateView,
    DeleteView,
)
from django.forms import modelform_factory

from apps.corecode.models import (
    AcademicSession,
    AcademicTerm,
    ExamType,
    StudentClass,
    Subject,
)
from apps.staffs.models import Staff, ClassTeacherAssignment
from apps.students.models import Student, StudentTermAssignment
from apps.result.grading import normalize_score
from apps.result.forms import (
    ExamWindowForm,
    ExamWindowStatusForm,
    WeightingSchemeForm,
    WeightingComponentFormSet,
    CrossWindowSchemeForm,
    CrossWindowComponentFormSet,
    TeachingAssignmentMultiForm,
    BulkTeachingAssignmentFormSet,
    MarkEntrySelectForm,
    MarkEntryFormSet,
    build_mark_entry_initial,
    ExamWindowScopeFormSet,
)
from apps.result.models import (
    CrossWindowScheme,
    CrossWindowComponent,
    ExamWindow,
    ExamWindowScope,
    WindowStatus,
    GradeScale,
    MarkEntry,
    ResultAggregate,
    ResultSubjectAggregate,
    TeachingAssignment,
    WeightingScheme,
    ResultActivity,
    EntryStatus,
    MAX_SCORE as ENTRY_MAX_SCORE,
)
from apps.result.utils import (
    get_current_context,
    get_current_window,
    grade_for_score,
    log_activity,
    user_is_academic_master,
    has_field as util_has_field,
    safe_reverse as util_safe_reverse,
    ta_qs_for_user as result_ta_qs_for_user,
    ta_qs_for_user_window as result_ta_qs_for_user_window,
    students_for_marks_grid as result_students_for_marks_grid,
    students_for_window_and_class as result_students_for_window_and_class,
    student_studies_subject as result_student_studies_subject,
    grade_scale_for_window as result_grade_scale_for_window,
    class_teacher_staff_for_window_class as result_class_teacher_staff_for_window_class,
    PRIMARY_MAX_SCORE,
)

try:
    from teachers.models import StudentClosingReport
except Exception:
    StudentClosingReport = None  # type: ignore

try:
    from teachers.selectors import (
        get_current_session_term as teacher_get_current_session_term,
        current_report_window as teacher_current_report_window,
        student_result_snapshot as teacher_student_result_snapshot,
    )
except Exception:
    teacher_get_current_session_term = None
    teacher_current_report_window = None
    teacher_student_result_snapshot = None

try:
    from sms import beem_service
except Exception:
    beem_service = None


logger = logging.getLogger(__name__)
User = get_user_model()

DEC2 = DecimalField(max_digits=7, decimal_places=2)
QZERO = D("0")
HUND = D("100")


def q2(x: Any) -> D:
    try:
        return D(x).quantize(D("0.01"))
    except Exception:
        return D("0.00")


def q1(x: Any) -> D:
    try:
        return D(x).quantize(D("0.1"), rounding=ROUND_HALF_UP)
    except Exception:
        return D("0.0")


def q0(x: Any) -> D:
    try:
        return D(x).quantize(D("0"), rounding=ROUND_HALF_UP)
    except Exception:
        return D("0")


def sex_letter(stu: Any) -> str:
    g = (getattr(stu, "gender", "") or getattr(stu, "sex", "") or "").strip().lower()
    if g.startswith("m"):
        return "M"
    if g.startswith("f"):
        return "F"
    return "—"


def has_field(model: Any, name: str) -> bool:
    try:
        model._meta.get_field(name)
        return True
    except FieldDoesNotExist:
        return False
    except Exception:
        return False


def safe_reverse(name: str, **kwargs) -> str:
    try:
        return reverse(name, kwargs=kwargs) if kwargs else reverse(name)
    except NoReverseMatch:
        try:
            return util_safe_reverse(name, **kwargs)
        except Exception:
            return ""


def multi_reverse(names: Iterable[str], **kwargs) -> str:
    for n in names:
        url = safe_reverse(n, **kwargs)
        if url:
            return url
    return ""


def result_status_label(letter: str) -> str:
    letter = (letter or "").upper()
    return {
        "A": "Excellent",
        "B": "Very Good",
        "C": "Good",
        "D": "Satisfactory",
        "E": "Weak",
        "F": "Fail",
    }.get(letter, "")


def pass_letters() -> tuple[str, ...]:
    return ("A", "B", "C", "D")


def student_name_Q(term: str) -> Q:
    term = (term or "").strip()
    q = Q()
    for f in ("firstname", "surname", "first_name", "last_name", "middle_name"):
        if has_field(Student, f):
            q |= Q(**{f"student__{f}__icontains": term})
    if has_field(Student, "admission_no"):
        q |= Q(student__admission_no__icontains=term)
    if has_field(Student, "registration_number"):
        q |= Q(student__registration_number__icontains=term)
    return q


def ta_qs_for_user(user):
    try:
        return result_ta_qs_for_user(user)
    except Exception:
        qs = TeachingAssignment.objects.all()
        if has_field(TeachingAssignment, "active"):
            qs = qs.filter(active=True)
        return qs.filter(Q(user=user) | Q(staff__user=user))


def ta_qs_for_user_window(user, window: Optional[ExamWindow]):
    try:
        return result_ta_qs_for_user_window(user, window)
    except Exception:
        qs = ta_qs_for_user(user)
        if window:
            if has_field(TeachingAssignment, "session") and getattr(window, "session_id", None):
                qs = qs.filter(Q(session__isnull=True) | Q(session=window.session))
            if has_field(TeachingAssignment, "term") and getattr(window, "term_id", None):
                qs = qs.filter(Q(term__isnull=True) | Q(term=window.term))
            try:
                if hasattr(window, "subjects") and window.subjects.exists():
                    qs = qs.filter(subject__in=window.subjects.all())
            except Exception:
                pass
        return qs


def subjects_for_class(
    sclass: Optional[StudentClass],
    window: Optional[ExamWindow] = None,
):
    if window is not None and hasattr(window, "subjects_for_class"):
        try:
            return window.subjects_for_class(sclass)
        except Exception:
            pass

    qs = Subject.objects.all()

    if sclass is not None:
        rel = getattr(sclass, "subjects", None)
        if rel is not None and hasattr(rel, "all"):
            try:
                qs = rel.all()
            except Exception:
                pass

    if window and hasattr(window, "subjects"):
        try:
            if window.subjects.exists():
                qs = qs.filter(pk__in=window.subjects.values_list("pk", flat=True))
        except Exception:
            pass

    return qs.distinct().order_by("name")


def window_covers_class_subject(
    window: ExamWindow,
    sclass: StudentClass,
    subject: Subject,
) -> bool:
    if hasattr(window, "covers_class_subject"):
        try:
            return window.covers_class_subject(sclass, subject)
        except Exception:
            pass

    cls_ok = True
    sub_ok = True

    try:
        if hasattr(window, "classes") and window.classes.exists():
            cls_ok = window.classes.filter(pk=sclass.pk).exists()
    except Exception:
        pass

    try:
        if hasattr(window, "subjects") and window.subjects.exists():
            sub_ok = window.subjects.filter(pk=subject.pk).exists()
    except Exception:
        pass

    return cls_ok and sub_ok


def resolve_window(request, *, for_class_id: Optional[int] = None) -> Optional[ExamWindow]:
    wid = (request.GET.get("window") or request.POST.get("window") or "").strip()
    if wid.isdigit():
        w = ExamWindow.objects.filter(pk=int(wid)).first()
        if w:
            return w

    try:
        w = get_current_window(create=False, user=request.user)
    except TypeError:
        w = get_current_window(create=False)
    if w:
        return w

    qs = ExamWindow.objects.filter(status=WindowStatus.PUBLISHED)
    if for_class_id:
        published_ids = (
            ResultAggregate.objects.filter(student__current_class_id=for_class_id)
            .values_list("window_id", flat=True)
            .distinct()
        )
        qs = qs.filter(pk__in=published_ids)
    return qs.order_by("-open_from", "-id").first()


# ─────────────────────────────────────────────────────────────
# SMS notification helpers
# sms app iko standalone: from sms import beem_service
# ─────────────────────────────────────────────────────────────
SMS_BASE_URL = getattr(settings, "SITE_BASE_URL", "").rstrip("/")
SMS_COUNTRY_PREFIX = getattr(settings, "SMS_DEFAULT_COUNTRY_PREFIX", "")
SMS_NOTIFY_SCHEME_CHANGES = getattr(settings, "SMS_NOTIFY_SCHEME_CHANGES", True)
SMS_NOTIFY_WINDOW_CREATE_TO_ASSIGNED = getattr(settings, "SMS_NOTIFY_WINDOW_CREATE_TO_ASSIGNED", True)
SMS_NOTIFY_WINDOW_OPEN_TO_ASSIGNED = getattr(settings, "SMS_NOTIFY_WINDOW_OPEN_TO_ASSIGNED", True)
SMS_NOTIFY_WINDOW_STATUS_TO_ALL = getattr(settings, "SMS_NOTIFY_WINDOW_STATUS_TO_ALL", True)


def _window_status_value(value) -> str:
    if hasattr(value, "value"):
        value = value.value
    return str(value or "").strip().lower()


def _sms_reverse_path(name: str, **kwargs) -> str:
    try:
        return reverse(name, kwargs=kwargs) if kwargs else reverse(name)
    except NoReverseMatch:
        try:
            return util_safe_reverse(name, **kwargs)
        except Exception:
            return ""


def _absolute_url(path: str) -> str:
    if not path:
        return ""
    return f"{SMS_BASE_URL}{path}" if SMS_BASE_URL and path.startswith("/") else path


def _normalize_msisdn(raw: str) -> Optional[str]:
    if not raw:
        return None

    s = re.sub(r"[^\d+]", "", str(raw).strip())
    if not s:
        return None

    if s.startswith("+"):
        s = s[1:]

    if s.startswith("0") and SMS_COUNTRY_PREFIX:
        prefix = SMS_COUNTRY_PREFIX.lstrip("+")
        s = f"{prefix}{s[1:]}"
    elif not s.startswith("255") and SMS_COUNTRY_PREFIX:
        prefix = SMS_COUNTRY_PREFIX.lstrip("+")
        if not s.startswith(prefix):
            s = f"{prefix}{s}"

    return s


def _staff_first_name(staff: Staff) -> str:
    return (
        getattr(staff, "firstname", None)
        or getattr(staff, "first_name", None)
        or ""
    )


def _staff_last_name(staff: Staff) -> str:
    return (
        getattr(staff, "surname", None)
        or getattr(staff, "last_name", None)
        or ""
    )


def _staff_phone(staff: Staff) -> Optional[str]:
    for field in (
        "phone",
        "phone_number",
        "mobile",
        "mobile_number",
        "telephone",
        "tel",
        "contact",
    ):
        if hasattr(staff, field):
            val = getattr(staff, field, None)
            if val:
                return _normalize_msisdn(val)

    user = getattr(staff, "user", None)
    if user:
        for field in ("phone", "phone_number", "mobile", "mobile_number"):
            if hasattr(user, field):
                val = getattr(user, field, None)
                if val:
                    return _normalize_msisdn(val)

    return None


def _staff_recipient_payload(staff: Staff) -> Optional[dict]:
    phone = _staff_phone(staff)
    if not phone:
        return None

    return {
        "dest_addr": phone,
        "first_name": str(_staff_first_name(staff) or ""),
        "last_name": str(_staff_last_name(staff) or ""),
    }


def _window_title(window: ExamWindow) -> str:
    return (
        getattr(window, "name", None)
        or f"{window.exam_type} {window.term} {window.session}"
    )


def _window_scope_teacher_ids(window: Optional[ExamWindow]) -> set[int]:
    ids: set[int] = set()
    if not window:
        return ids

    try:
        if hasattr(window, "scope_rows"):
            ids.update(
                window.scope_rows.exclude(teacher_id__isnull=True).values_list("teacher_id", flat=True)
            )
    except Exception:
        pass

    return {int(x) for x in ids if x}


def _window_assigned_staff_ids(window: Optional[ExamWindow]) -> List[int]:
    if not window:
        return []

    ta = TeachingAssignment.objects.all()

    if util_has_field(TeachingAssignment, "active"):
        ta = ta.filter(active=True)

    try:
        covered_cls_ids = [c.id for c in window.student_classes()]
        if covered_cls_ids:
            ta = ta.filter(student_class_id__in=covered_cls_ids)
    except Exception:
        pass

    try:
        if hasattr(window, "subjects") and window.subjects.exists():
            ta = ta.filter(subject__in=window.subjects.all())
    except Exception:
        pass

    ids = set(ta.values_list("staff_id", flat=True).distinct())
    ids.update(_window_scope_teacher_ids(window))
    return sorted(int(x) for x in ids if x)


def _staff_queryset_for_window(window: Optional[ExamWindow], only_assigned: bool = False):
    qs = Staff.objects.all()
    if only_assigned and window:
        ids = _window_assigned_staff_ids(window)
        qs = qs.filter(id__in=ids) if ids else Staff.objects.none()
    return qs


def _collect_staff_recipients(
    window: Optional[ExamWindow] = None,
    *,
    only_assigned: bool = False,
) -> List[dict]:
    recipients: Dict[str, dict] = {}

    for staff in _staff_queryset_for_window(window, only_assigned=only_assigned):
        payload = _staff_recipient_payload(staff)
        if payload and payload.get("dest_addr"):
            recipients[payload["dest_addr"]] = payload

    return list(recipients.values())


def _collect_staff_recipients_for_class(sclass: Optional[StudentClass]) -> List[dict]:
    if not sclass:
        return _collect_staff_recipients(window=None, only_assigned=False)

    qs = Staff.objects.filter(
        id__in=TeachingAssignment.objects.filter(student_class=sclass).values_list("staff_id", flat=True).distinct()
    )

    recipients: Dict[str, dict] = {}
    for staff in qs:
        payload = _staff_recipient_payload(staff)
        if payload and payload.get("dest_addr"):
            recipients[payload["dest_addr"]] = payload

    return list(recipients.values())


def _send_sms_bulk(recipients: List[dict], message: str, *, tag: str = "") -> bool:
    if not recipients or not message:
        return False

    if beem_service is None:
        logger.warning("beem_service not available. SMS skipped [%s]", tag)
        return False

    try:
        if hasattr(beem_service, "send_sms"):
            response = beem_service.send_sms(message=message, recipients=recipients)
        else:
            logger.warning("beem_service.send_sms missing. SMS skipped [%s]", tag)
            return False

        success = bool(response.get("successful")) and str(response.get("successful")).lower() not in {
            "0",
            "false",
            "none",
        }

        if success:
            logger.info("SMS sent successfully [%s] to %s recipients", tag, len(recipients))
        else:
            logger.warning("SMS send returned non-success [%s]: %s", tag, response)

        return success
    except TypeError:
        try:
            response = beem_service.send_sms(message, recipients)
            success = bool(response.get("successful")) and str(response.get("successful")).lower() not in {
                "0",
                "false",
                "none",
            }
            if success:
                logger.info("SMS sent successfully [%s] to %s recipients", tag, len(recipients))
            else:
                logger.warning("SMS send returned non-success [%s]: %s", tag, response)
            return success
        except Exception as exc:
            logger.exception("SMS send failed [%s]: %s", tag, exc)
            return False
    except Exception as exc:
        logger.exception("SMS send failed [%s]: %s", tag, exc)
        return False


def notify_window_created(window: ExamWindow) -> None:
    if not SMS_NOTIFY_WINDOW_CREATE_TO_ASSIGNED:
        return

    recipients = _collect_staff_recipients(window, only_assigned=True)
    if not recipients:
        return

    entry_url = _absolute_url(_sms_reverse_path("academic:entry-select"))
    title = _window_title(window)
    current_status = _window_status_value(getattr(window, "status", ""))

    if current_status == _window_status_value(WindowStatus.OPEN):
        msg = (
            f"{getattr(settings, 'SCHOOL_SHORT_NAME', 'School')}: "
            f"Exam window CREATED and OPEN for {title}. "
            f"Tafadhali anzeni kujaza marks za masomo yenu. {entry_url}"
        )
    else:
        msg = (
            f"{getattr(settings, 'SCHOOL_SHORT_NAME', 'School')}: "
            f"Exam window CREATED for {title}. "
            f"Jiandaeni kwa ujazaji wa marks. {entry_url}"
        )

    _send_sms_bulk(recipients, msg, tag=f"window_created:{window.id}")


def notify_window_open(window: ExamWindow) -> None:
    if not SMS_NOTIFY_WINDOW_OPEN_TO_ASSIGNED:
        return

    recipients = _collect_staff_recipients(window, only_assigned=True)
    if not recipients:
        return

    entry_url = _absolute_url(_sms_reverse_path("academic:entry-select"))
    title = _window_title(window)
    msg = (
        f"{getattr(settings, 'SCHOOL_SHORT_NAME', 'School')}: "
        f"Entry window OPEN for {title}. "
        f"Tafadhali anzeni kujaza marks za masomo husika. {entry_url}"
    )
    _send_sms_bulk(recipients, msg, tag=f"window_open:{window.id}")


def notify_window_closed(window: ExamWindow) -> None:
    if not SMS_NOTIFY_WINDOW_STATUS_TO_ALL:
        return

    recipients = _collect_staff_recipients(window, only_assigned=False)
    if not recipients:
        return

    title = _window_title(window)
    msg = (
        f"{getattr(settings, 'SCHOOL_SHORT_NAME', 'School')}: "
        f"Entry window CLOSED for {title}. "
        f"Hakuna ujazaji mpya wa marks unaoruhusiwa kwa sasa."
    )
    _send_sms_bulk(recipients, msg, tag=f"window_closed:{window.id}")


def notify_window_locked(window: ExamWindow) -> None:
    if not SMS_NOTIFY_WINDOW_STATUS_TO_ALL:
        return

    recipients = _collect_staff_recipients(window, only_assigned=False)
    if not recipients:
        return

    title = _window_title(window)
    msg = (
        f"{getattr(settings, 'SCHOOL_SHORT_NAME', 'School')}: "
        f"Exam window LOCKED for {title}. "
        f"Mabadiliko ya marks yamezuiwa hadi taarifa nyingine."
    )
    _send_sms_bulk(recipients, msg, tag=f"window_locked:{window.id}")


def notify_results_published(window: ExamWindow) -> None:
    if not SMS_NOTIFY_WINDOW_STATUS_TO_ALL:
        return

    recipients = _collect_staff_recipients(window, only_assigned=False)
    if not recipients:
        return

    results_url = _absolute_url(_sms_reverse_path("academic:results-index"))
    title = _window_title(window)
    msg = (
        f"{getattr(settings, 'SCHOOL_SHORT_NAME', 'School')}: "
        f"Results PUBLISHED for {title}. "
        f"Tafadhali angalia mfumo kwa taarifa zaidi. {results_url}"
    )
    _send_sms_bulk(recipients, msg, tag=f"results_published:{window.id}")


def notify_window_status_change(window: ExamWindow, *, previous_status=None) -> None:
    current_status = _window_status_value(getattr(window, "status", ""))
    old_status = _window_status_value(previous_status)

    if old_status and current_status == old_status:
        return

    if current_status == _window_status_value(WindowStatus.OPEN):
        notify_window_open(window)
    elif current_status == _window_status_value(WindowStatus.CLOSED):
        notify_window_closed(window)
    elif current_status == _window_status_value(WindowStatus.LOCKED):
        notify_window_locked(window)
    elif current_status == _window_status_value(WindowStatus.PUBLISHED):
        notify_results_published(window)


def notify_scheme_change(scheme: CrossWindowScheme, *, action: str) -> None:
    if not SMS_NOTIFY_SCHEME_CHANGES:
        return

    recipients = _collect_staff_recipients_for_class(getattr(scheme, "student_class", None))
    if not recipients:
        return

    target = str(getattr(scheme, "target_exam_type", "") or "Target")
    klass = str(getattr(getattr(scheme, "student_class", None), "name", "All classes"))
    url = _absolute_url(_sms_reverse_path("academic:combine-list"))

    msg = (
        f"{getattr(settings, 'SCHOOL_SHORT_NAME', 'School')}: Combine scheme {action}: "
        f"{scheme.name} • {target} • {klass}. {url}"
    )
    _send_sms_bulk(recipients, msg, tag=f"scheme_{action}:{getattr(scheme, 'id', 'deleted')}")


# ─────────────────────────────────────────────────────────────
# Class Teacher integration helpers
# ─────────────────────────────────────────────────────────────
def _first_existing_field(model, names: Iterable[str]) -> Optional[str]:
    for name in names:
        try:
            if util_has_field(model, name):
                return name
        except Exception:
            pass
    return None


CT_ASSIGN_SESSION_FIELD = _first_existing_field(
    ClassTeacherAssignment,
    ("session", "academic_session"),
)
CT_ASSIGN_TERM_FIELD = _first_existing_field(
    ClassTeacherAssignment,
    ("term", "academic_term"),
)


def _ct_current_session_term():
    try:
        if callable(teacher_get_current_session_term):
            session, term = teacher_get_current_session_term()
            if session or term:
                return session, term
    except Exception:
        pass

    session = AcademicSession.objects.filter(current=True).first()
    term = AcademicTerm.objects.filter(current=True).first()
    return session, term


def _ct_assignment_filter_kwargs(session=None, term=None) -> dict:
    data = {}
    if session and CT_ASSIGN_SESSION_FIELD:
        data[CT_ASSIGN_SESSION_FIELD] = session
    if term and CT_ASSIGN_TERM_FIELD:
        data[CT_ASSIGN_TERM_FIELD] = term
    return data


def _ct_report_filter_kwargs(session=None, term=None) -> dict:
    data = {}

    if StudentClosingReport is None:
        return data

    if session and has_field(StudentClosingReport, "academic_session"):
        data["academic_session"] = session
    elif session and has_field(StudentClosingReport, "session"):
        data["session"] = session

    if term and has_field(StudentClosingReport, "academic_term"):
        data["academic_term"] = term
    elif term and has_field(StudentClosingReport, "term"):
        data["term"] = term

    return data


def _ct_student_name(student) -> str:
    first = getattr(student, "firstname", None) or getattr(student, "first_name", None) or ""
    middle = getattr(student, "middle_name", None) or ""
    last = getattr(student, "surname", None) or getattr(student, "last_name", None) or ""
    parts = [str(p).strip() for p in (first, middle, last) if str(p).strip()]
    return " ".join(parts) or f"Student #{getattr(student, 'id', '')}"


def _ct_staff_name(staff) -> str:
    if not staff:
        return "—"
    first = getattr(staff, "firstname", None) or getattr(staff, "first_name", None) or ""
    middle = getattr(staff, "middle_name", None) or ""
    last = getattr(staff, "surname", None) or getattr(staff, "last_name", None) or ""
    parts = [str(p).strip() for p in (first, middle, last) if str(p).strip()]
    return " ".join(parts) or str(staff)


def _ct_student_order_fields() -> list[str]:
    fields = []
    for f in ("surname", "last_name", "firstname", "first_name", "middle_name"):
        if has_field(Student, f):
            fields.append(f)
    return fields or ["id"]


def _ct_students_for_class(student_class, session=None, term=None):
    qs = Student.objects.filter(current_class=student_class)

    if has_field(Student, "current_status"):
        qs = qs.filter(current_status="active")
    if has_field(Student, "completed"):
        qs = qs.filter(completed=False)

    if session and term:
        assigned_ids = StudentTermAssignment.objects.filter(
            academic_session=session,
            academic_term=term,
            student__current_class=student_class,
        ).values_list("student_id", flat=True)
        qs = qs.filter(id__in=assigned_ids)

    return qs.order_by(*_ct_student_order_fields())


def _ct_report_is_complete(report) -> bool:
    if not report:
        return False

    is_complete_attr = getattr(report, "is_complete", None)
    if callable(is_complete_attr):
        try:
            return bool(is_complete_attr())
        except Exception:
            pass
    elif is_complete_attr is not None:
        try:
            return bool(is_complete_attr)
        except Exception:
            pass

    required_fields = [
        "punctuality",
        "conduct",
        "academic_commitment",
        "cleanliness",
        "participation_in_class",
        "games_and_sports",
        "club_and_service",
        "class_teacher_remark",
        "parent_guidance",
        "next_term_target",
    ]
    for field in required_fields:
        if hasattr(report, field):
            value = getattr(report, field, None)
            if value is None or str(value).strip() == "":
                return False

    return True


def _ct_snapshot_get(snapshot: Any, key: str, default=None):
    if isinstance(snapshot, dict):
        return snapshot.get(key, default)
    return getattr(snapshot, key, default)


def _build_class_teacher_assignment_form():
    base_fields = ["staff", "student_class"]

    if CT_ASSIGN_SESSION_FIELD:
        base_fields.append(CT_ASSIGN_SESSION_FIELD)
    if CT_ASSIGN_TERM_FIELD:
        base_fields.append(CT_ASSIGN_TERM_FIELD)

    for optional in ("active", "note", "valid_from", "valid_to"):
        if util_has_field(ClassTeacherAssignment, optional):
            base_fields.append(optional)

    BaseForm = modelform_factory(ClassTeacherAssignment, fields=base_fields)

    class AcademicClassTeacherAssignmentForm(BaseForm):
        class Meta(BaseForm.Meta):
            model = ClassTeacherAssignment
            fields = base_fields

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            current_session, current_term = _ct_current_session_term()

            if "staff" in self.fields:
                self.fields["staff"].queryset = Staff.objects.all().order_by("surname", "firstname")

            if "student_class" in self.fields:
                self.fields["student_class"].queryset = StudentClass.objects.all().order_by("name")

            if (
                CT_ASSIGN_SESSION_FIELD
                and CT_ASSIGN_SESSION_FIELD in self.fields
                and not self.initial.get(CT_ASSIGN_SESSION_FIELD)
            ):
                self.initial[CT_ASSIGN_SESSION_FIELD] = current_session

            if (
                CT_ASSIGN_TERM_FIELD
                and CT_ASSIGN_TERM_FIELD in self.fields
                and not self.initial.get(CT_ASSIGN_TERM_FIELD)
            ):
                self.initial[CT_ASSIGN_TERM_FIELD] = current_term

        def clean(self):
            cleaned = super().clean()

            staff = cleaned.get("staff")
            student_class = cleaned.get("student_class")
            session = cleaned.get(CT_ASSIGN_SESSION_FIELD) if CT_ASSIGN_SESSION_FIELD else None
            term = cleaned.get(CT_ASSIGN_TERM_FIELD) if CT_ASSIGN_TERM_FIELD else None

            if not (staff and student_class):
                return cleaned

            duplicate_qs = ClassTeacherAssignment.objects.filter(
                student_class=student_class,
                **_ct_assignment_filter_kwargs(session=session, term=term),
            )
            if self.instance.pk:
                duplicate_qs = duplicate_qs.exclude(pk=self.instance.pk)

            if duplicate_qs.exists():
                raise forms.ValidationError(
                    f"{student_class} already has a class teacher assignment for the selected session/term."
                )

            return cleaned

    return AcademicClassTeacherAssignmentForm


AcademicClassTeacherAssignmentForm = _build_class_teacher_assignment_form()


class AcademicHomeView(LoginRequiredMixin, TemplateView):
    template_name = "academic/home.html"

    def _window_entry_summary(self, window: Optional[ExamWindow]) -> dict:
        data = {
            "expected_entries": 0,
            "entered_entries": 0,
            "completion_pct": 0.0,
            "assigned_teachers_count": 0,
            "classes_count": 0,
            "subjects_count": 0,
            "students_count": 0,
        }

        if not window:
            return data

        classes = list(window.student_classes())
        data["classes_count"] = len(classes)

        subject_ids = set()
        student_ids = set()
        expected_entries = 0
        entered_entries = 0

        for klass in classes:
            class_subjects = list(subjects_for_class(klass, window=window))
            for subject in class_subjects:
                subject_ids.add(subject.id)
                try:
                    students_qs = result_students_for_marks_grid(window, klass, subject)
                except Exception:
                    students_qs = Student.objects.filter(current_class=klass)
                    if has_field(Student, "current_status"):
                        students_qs = students_qs.filter(current_status="active")

                count_students = students_qs.count()
                expected_entries += count_students
                student_ids.update(students_qs.values_list("id", flat=True))

                entered_entries += MarkEntry.objects.filter(
                    window=window,
                    subject=subject,
                    student__in=students_qs,
                ).count()

        data["subjects_count"] = len(subject_ids)
        data["students_count"] = len(student_ids)
        data["expected_entries"] = expected_entries
        data["entered_entries"] = entered_entries
        data["completion_pct"] = round((entered_entries / expected_entries) * 100, 1) if expected_entries else 0.0
        data["assigned_teachers_count"] = _staff_queryset_for_window(window, only_assigned=True).count()

        return data

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)

        session, term, exam = get_current_context()

        try:
            window = get_current_window(create=False, user=self.request.user)
        except TypeError:
            window = get_current_window(create=False)

        is_master = user_is_academic_master(self.request.user)
        entry_summary = self._window_entry_summary(window)

        published_qs = (
            ResultAggregate.objects.values(
                "window_id",
                "window__name",
                "window__exam_type__name",
                "window__session__name",
                "window__term__name",
            )
            .annotate(n=Count("id"), avg=Avg("overall_average"))
            .order_by("-window_id")
        )
        published = list(published_qs)

        by_exam = defaultdict(lambda: {"count": 0, "sum": D("0")})
        for row in published:
            key = row["window__exam_type__name"] or "—"
            by_exam[key]["count"] += 1
            if row["avg"] is not None:
                by_exam[key]["sum"] += D(str(row["avg"]))

        published_by_exam = [
            {
                "exam": exam_name,
                "count": meta["count"],
                "avg": float((meta["sum"] / D(meta["count"])).quantize(D("0.1"))) if meta["count"] else 0.0,
            }
            for exam_name, meta in sorted(by_exam.items())
        ]

        approval_count = 0
        rejected_count = 0
        approved_in_window = 0
        chart_status = {"draft": 0, "submitted": 0, "approved": 0, "rejected": 0}

        if window:
            status_rows = (
                MarkEntry.objects.filter(window=window)
                .values("status")
                .annotate(n=Count("id"))
            )
            for row in status_rows:
                key = str(row["status"]).lower()
                if key in chart_status:
                    chart_status[key] = row["n"]

            approval_count = chart_status.get("submitted", 0)
            rejected_count = chart_status.get("rejected", 0)
            approved_in_window = chart_status.get("approved", 0)

        recent_activity = []
        for item in ResultActivity.objects.all().order_by("-created_at")[:8]:
            recent_activity.append(
                {
                    "title": item.title,
                    "meta": item.meta,
                    "time_ago": f"{timesince(item.created_at, timezone.now())} ago",
                }
            )

        chart_subjects = []
        if window:
            sums = defaultdict(D)
            counts = defaultdict(int)

            for entry in MarkEntry.objects.filter(window=window).select_related("subject"):
                total = entry.final_total()
                if total is None:
                    continue
                sums[entry.subject_id] += D(str(total))
                counts[entry.subject_id] += 1

            if sums:
                name_map = dict(
                    Subject.objects.filter(id__in=sums.keys()).values_list("id", "name")
                )
                for sid, total in sums.items():
                    if counts[sid]:
                        avg = (total / D(counts[sid])).quantize(D("0.1"))
                        chart_subjects.append(
                            {
                                "label": name_map.get(sid, f"Subject {sid}"),
                                "value": float(avg),
                            }
                        )
                chart_subjects.sort(key=lambda x: x["value"], reverse=True)

        latest_windows = (
            ExamWindow.objects.select_related("session", "term", "exam_type", "weighting")
            .order_by("-created_at", "-id")[:6]
        )

        window_status_counts = (
            ExamWindow.objects.values("status")
            .annotate(n=Count("id"))
            .order_by("status")
        )

        pending_classes = []
        if window:
            rows = (
                MarkEntry.objects.filter(window=window)
                .values("student__current_class_id", "student__current_class__name")
                .annotate(
                    submitted=Count("id", filter=Q(status=EntryStatus.SUBMITTED)),
                    approved=Count("id", filter=Q(status=EntryStatus.APPROVED)),
                    rejected=Count("id", filter=Q(status=EntryStatus.REJECTED)),
                    total=Count("id"),
                )
                .order_by("student__current_class__name")
            )
            pending_classes = list(rows)

        cw_active_qs = (
            CrossWindowScheme.objects.filter(is_active=True)
            .select_related("target_exam_type", "student_class")
            .prefetch_related("components")
            .order_by("target_exam_type__name", "student_class__name", "name")
        )

        ctx.update(
            current_session=session,
            current_term=term,
            current_exam=exam,
            exam_window=window,
            entry_is_open=bool(
                window and _window_status_value(getattr(window, "status", "")) == _window_status_value(WindowStatus.OPEN)
            ),
            is_master=is_master,

            published_windows=published,
            published_reports_count=len(published),
            published_by_exam=published_by_exam,
            approval_count=approval_count,
            rejected_count=rejected_count,
            approved_in_window=approved_in_window,
            assignments_count=TeachingAssignment.objects.count() if is_master else ta_qs_for_user(self.request.user).count(),
            open_subjects_count=entry_summary["subjects_count"] or Subject.objects.count(),
            assigned_teachers_count=entry_summary["assigned_teachers_count"],
            window_students_count=entry_summary["students_count"],
            expected_entries=entry_summary["expected_entries"],
            entered_entries=entry_summary["entered_entries"],
            entry_completion_pct=entry_summary["completion_pct"],

            recent_activity=recent_activity,
            chart_status=chart_status,
            chart_subjects=chart_subjects,
            latest_windows=latest_windows,
            window_status_counts=list(window_status_counts),
            pending_classes=pending_classes,

            cw_schemes=list(cw_active_qs[:6]),
            cw_total=CrossWindowScheme.objects.count(),

            can_publish=bool(
                is_master
                and window
                and approved_in_window
                and window.status != WindowStatus.PUBLISHED
            ),
            publish_post_url=(safe_reverse("academic:window-status", pk=window.id) if window else ""),
            approve_window_url=(
                multi_reverse(
                    [
                        "academic:results-approve-window",
                        "academic:approve-window",
                        "academic:moderation-approve-window",
                    ],
                    pk=getattr(window, "id", None),
                )
                if window else ""
            ),
            rejected_url=safe_reverse("academic:moderation-rejected"),
            kpi_links={
                "assignments": safe_reverse("academic:assign-list"),
                "subjects": multi_reverse(["academic:acad-subjects", "academic:assign-list"]),
                "pending": safe_reverse("academic:moderation-queue"),
                "published": safe_reverse("academic:results-index"),
                "entry": safe_reverse("academic:entry-select"),
                "windows": safe_reverse("academic:window-list"),
                "rejected": safe_reverse("academic:moderation-rejected"),
            },
        )
        return ctx


class AcademicMasterRequiredMixin(LoginRequiredMixin, UserPassesTestMixin):
    def test_func(self):
        return user_is_academic_master(self.request.user)


class AcademicExamWindowListView(LoginRequiredMixin, ListView):
    model = ExamWindow
    template_name = "academic/window_list.html"
    context_object_name = "windows"
    paginate_by = 18

    def get_queryset(self):
        qs = (
            ExamWindow.objects.select_related("session", "term", "exam_type", "weighting")
            .prefetch_related("classes", "subjects", "scope_rows")
            .order_by("-created_at", "-id")
        )

        status = (self.request.GET.get("status") or "").strip()
        q = (self.request.GET.get("q") or "").strip()

        if status:
            qs = qs.filter(status=status)

        if q:
            qs = qs.filter(
                Q(name__icontains=q)
                | Q(exam_type__name__icontains=q)
                | Q(session__name__icontains=q)
                | Q(term__name__icontains=q)
            )

        return qs.annotate(
            comp_pct=Coalesce(
                Sum("weighting__components__weight_pct", output_field=DEC2),
                Value(D("0"), output_field=DEC2),
                output_field=DEC2,
            ),
            classes_count=Count("classes", distinct=True),
            subjects_count=Count("subjects", distinct=True),
            scope_count=Count("scope_rows", distinct=True),
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)

        base_qs = ExamWindow.objects.all()
        current_window = None
        try:
            current_window = get_current_window(create=False, user=self.request.user)
        except TypeError:
            current_window = get_current_window(create=False)
        except Exception:
            current_window = None

        status_rows = (
            base_qs.values("status")
            .annotate(n=Count("id"))
            .order_by("status")
        )
        status_map = {str(r["status"]).lower(): r["n"] for r in status_rows}

        ctx.update(
            q=self.request.GET.get("q", ""),
            status=self.request.GET.get("status", ""),
            is_master=user_is_academic_master(self.request.user),
            total_windows=base_qs.count(),
            draft_count=status_map.get(_window_status_value(WindowStatus.DRAFT), 0),
            open_count=status_map.get(_window_status_value(WindowStatus.OPEN), 0),
            closed_count=status_map.get(_window_status_value(WindowStatus.CLOSED), 0),
            locked_count=status_map.get(_window_status_value(WindowStatus.LOCKED), 0),
            published_count=status_map.get(_window_status_value(WindowStatus.PUBLISHED), 0),
            current_window=current_window,
        )
        return ctx


class AcademicExamWindowDetailView(LoginRequiredMixin, DetailView):
    model = ExamWindow
    template_name = "academic/window_detail.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        w: ExamWindow = self.object

        classes = list(w.student_classes()) or list(StudentClass.objects.order_by("name"))
        grid = []

        total_expected = 0
        total_entered = 0
        subject_ids = set()
        student_ids = set()

        for c in classes:
            class_subjects = list(subjects_for_class(c, window=w))
            if not class_subjects:
                class_subjects = list(Subject.objects.order_by("name"))

            row = {"class": c, "cells": []}
            for s in class_subjects:
                subject_ids.add(s.id)
                covered = window_covers_class_subject(w, c, s)

                if not covered:
                    row["cells"].append(
                        {"subject": s, "covered": False, "entered": 0, "expected": 0, "pct": 0.0}
                    )
                    continue

                try:
                    expected_qs = result_students_for_marks_grid(w, c, s)
                    expected = expected_qs.count()
                    entered = MarkEntry.objects.filter(
                        window=w,
                        subject=s,
                        student__in=expected_qs,
                    ).count()
                    student_ids.update(expected_qs.values_list("id", flat=True))
                except Exception:
                    fallback_students = Student.objects.filter(current_class=c)
                    if has_field(Student, "current_status"):
                        fallback_students = fallback_students.filter(current_status="active")
                    expected = fallback_students.count()
                    entered = MarkEntry.objects.filter(
                        window=w,
                        subject=s,
                        student__current_class=c,
                    ).count()
                    student_ids.update(fallback_students.values_list("id", flat=True))

                total_expected += expected
                total_entered += entered
                pct = round((entered / expected) * 100, 1) if expected else 0.0

                row["cells"].append(
                    {
                        "subject": s,
                        "covered": True,
                        "entered": entered,
                        "expected": expected,
                        "pct": pct,
                    }
                )
            grid.append(row)

        totals = (
            MarkEntry.objects.filter(window=w)
            .values("status")
            .annotate(n=Count("id"))
        )
        status_counts = {
            EntryStatus.DRAFT: 0,
            EntryStatus.SUBMITTED: 0,
            EntryStatus.APPROVED: 0,
            EntryStatus.REJECTED: 0,
        }
        for t in totals:
            status_counts[str(t["status"]).lower()] = t["n"]

        completion_pct = round((total_entered / total_expected) * 100, 1) if total_expected else 0.0

        ctx.update(
            classes=classes,
            grid=grid,
            status_counts=status_counts,
            can_manage=user_is_academic_master(self.request.user),
            classes_count=len(classes),
            subjects_count=len(subject_ids),
            students_count=len(student_ids),
            expected_entries=total_expected,
            entered_entries=total_entered,
            completion_pct=completion_pct,
            assigned_teachers_count=len(_window_assigned_staff_ids(w)),
            can_publish=(
                user_is_academic_master(self.request.user)
                and status_counts.get(EntryStatus.APPROVED, 0) > 0
                and _window_status_value(w.status) != _window_status_value(WindowStatus.PUBLISHED)
            ),
        )
        return ctx


class _ExamWindowScopeMixin:
    scope_prefix = "scope"

    def _scope_posted(self):
        return f"{self.scope_prefix}-TOTAL_FORMS" in self.request.POST

    def _build_scope_formset(self, *, instance, data=None):
        return ExamWindowScopeFormSet(
            data=data,
            instance=instance,
            prefix=self.scope_prefix,
        )


class AcademicExamWindowCreateView(_ExamWindowScopeMixin, AcademicMasterRequiredMixin, CreateView):
    model = ExamWindow
    form_class = ExamWindowForm
    template_name = "academic/window_form.html"
    success_url = reverse_lazy("academic:window-list")

    def get_initial(self):
        initial = super().get_initial()
        session, term, exam = get_current_context()

        if session:
            initial["session"] = session
        if term:
            initial["term"] = term
        if exam:
            initial["exam_type"] = exam

        initial.setdefault("status", WindowStatus.DRAFT)
        initial.setdefault("open_from", "")
        initial.setdefault("open_to", "")
        return initial

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["user"] = self.request.user
        return kwargs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        form = kwargs.get("form") or ctx.get("form")

        if self.request.method == "POST" and self._scope_posted():
            ctx["scope_formset"] = self._build_scope_formset(
                instance=form.instance,
                data=self.request.POST,
            )
        else:
            instance = form.instance if form is not None else ExamWindow()
            ctx["scope_formset"] = self._build_scope_formset(instance=instance)

        return ctx

    def form_valid(self, form):
        validate_scope = self._scope_posted()
        scope_formset = self._build_scope_formset(
            instance=form.instance,
            data=self.request.POST if validate_scope else None,
        )

        if validate_scope and not scope_formset.is_valid():
            messages.error(self.request, "Please fix the scope rows.")
            return self.render_to_response(
                self.get_context_data(form=form, scope_formset=scope_formset)
            )

        with transaction.atomic():
            obj = form.save(commit=False)

            if has_field(ExamWindow, "created_by") and not getattr(obj, "created_by_id", None):
                obj.created_by = self.request.user

            if "open_now" in self.request.POST:
                obj.status = WindowStatus.OPEN
                obj.open_from = timezone.now()
                obj.open_to = None
            else:
                if not obj.status:
                    obj.status = WindowStatus.DRAFT
                if obj.status == WindowStatus.OPEN and not obj.open_from:
                    obj.open_from = timezone.now()

            obj.save()
            form.save_m2m()

            if validate_scope:
                scope_formset.instance = obj
                scope_formset.save()

        self.object = obj

        messages.success(self.request, "Exam window created successfully.")
        log_activity(
            self.request.user,
            "open" if _window_status_value(obj.status) == _window_status_value(WindowStatus.OPEN) else "draft",
            f"Created exam window • {obj.name}",
            meta=f"{obj.session} • {obj.term} • {obj.exam_type}",
        )

        transaction.on_commit(lambda: notify_window_created(obj))

        return redirect(self.get_success_url())


class AcademicExamWindowUpdateView(_ExamWindowScopeMixin, AcademicMasterRequiredMixin, UpdateView):
    model = ExamWindow
    form_class = ExamWindowForm
    template_name = "academic/window_form.html"

    def get_success_url(self):
        return reverse_lazy("academic:window-detail", kwargs={"pk": self.object.pk})

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["user"] = self.request.user
        return kwargs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        form = kwargs.get("form") or ctx.get("form")

        if self.request.method == "POST" and self._scope_posted():
            ctx["scope_formset"] = self._build_scope_formset(
                instance=self.object,
                data=self.request.POST,
            )
        else:
            ctx["scope_formset"] = self._build_scope_formset(instance=self.object)

        return ctx

    def form_valid(self, form):
        previous_status = self.object.status

        validate_scope = self._scope_posted()
        scope_formset = self._build_scope_formset(
            instance=self.object,
            data=self.request.POST if validate_scope else None,
        )

        if validate_scope and not scope_formset.is_valid():
            messages.error(self.request, "Please fix the scope rows.")
            return self.render_to_response(
                self.get_context_data(form=form, scope_formset=scope_formset)
            )

        with transaction.atomic():
            obj = form.save(commit=False)

            if "open_now" in self.request.POST:
                obj.status = WindowStatus.OPEN
                obj.open_from = timezone.now()
                obj.open_to = None
            elif "close_now" in self.request.POST:
                obj.status = WindowStatus.CLOSED
                obj.open_to = timezone.now()
            else:
                if obj.status == WindowStatus.OPEN and not obj.open_from:
                    obj.open_from = timezone.now()

            obj.save()
            form.save_m2m()

            if validate_scope:
                scope_formset.instance = obj
                scope_formset.save()

        self.object = obj

        messages.success(self.request, "Exam window updated successfully.")
        log_activity(
            self.request.user,
            "draft",
            f"Updated exam window • {obj.name}",
            meta=f"{obj.session} • {obj.term} • {obj.exam_type}",
        )

        transaction.on_commit(lambda: notify_window_status_change(obj, previous_status=previous_status))

        return redirect(self.get_success_url())


class AcademicExamWindowDeleteView(AcademicMasterRequiredMixin, DeleteView):
    model = ExamWindow
    template_name = "academic/confirm_delete.html"
    success_url = reverse_lazy("academic:window-list")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        w: ExamWindow = self.object
        ctx["entries_count"] = MarkEntry.objects.filter(window=w).count()
        ctx["published_count"] = ResultAggregate.objects.filter(window=w).count()
        return ctx

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        if self.object.status == WindowStatus.PUBLISHED:
            messages.error(self.request, "Cannot delete a published window.")
            return redirect("academic:window-detail", pk=self.object.pk)

        name = self.object.name
        self.object.delete()
        messages.success(self.request, f"Deleted exam window • {name}.")
        log_activity(request.user, "close", f"Deleted exam window • {name}")
        return redirect(self.success_url)


class AcademicExamWindowStatusView(AcademicMasterRequiredMixin, FormView):
    form_class = ExamWindowStatusForm
    template_name = "academic/window_status.html"

    def dispatch(self, request, *args, **kwargs):
        self.window = get_object_or_404(ExamWindow, pk=kwargs.get("pk"))
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["window"] = self.window
        return ctx

    def form_valid(self, form):
        action = form.cleaned_data["action"]
        w = self.window
        previous_status = w.status

        if action == "open":
            w.status = WindowStatus.OPEN
            w.open_from = w.open_from or timezone.now()
            messages.success(self.request, "Window opened for entry.")
            log_activity(
                self.request.user,
                "open",
                f"Opened entry window • {w.name}",
                meta=f"{w.session} • {w.term} • {w.exam_type}",
            )
            w.save(update_fields=["status", "open_from"])
            transaction.on_commit(lambda: notify_window_status_change(w, previous_status=previous_status))
            return redirect("academic:window-detail", pk=w.pk)

        if action == "close":
            w.status = WindowStatus.CLOSED
            w.open_to = timezone.now()
            update_fields = ["status", "open_to"]

            if has_field(ExamWindow, "closed_by"):
                w.closed_by = self.request.user
                update_fields.append("closed_by")

            messages.info(self.request, "Window closed for entry.")
            log_activity(
                self.request.user,
                "close",
                f"Closed entry window • {w.name}",
                meta=f"{w.session} • {w.term} • {w.exam_type}",
            )
            w.save(update_fields=update_fields)
            transaction.on_commit(lambda: notify_window_status_change(w, previous_status=previous_status))
            return redirect("academic:window-detail", pk=w.pk)

        if action == "lock":
            w.status = WindowStatus.LOCKED
            messages.warning(self.request, "Window locked.")
            log_activity(
                self.request.user,
                "lock",
                f"Locked window • {w.name}",
                meta=f"{w.session} • {w.term} • {w.exam_type}",
            )
            w.save(update_fields=["status"])
            transaction.on_commit(lambda: notify_window_status_change(w, previous_status=previous_status))
            return redirect("academic:window-detail", pk=w.pk)

        if action == "publish":
            ok, msg = compute_and_publish(w, self.request.user)
            if not ok:
                messages.error(self.request, f"Publish failed: {msg}")
                return redirect("academic:window-detail", pk=w.pk)

            w.status = WindowStatus.PUBLISHED
            update_fields = ["status"]

            if has_field(ExamWindow, "published_by"):
                w.published_by = self.request.user
                update_fields.append("published_by")

            messages.success(self.request, "Results published.")
            log_activity(
                self.request.user,
                "publish",
                f"Published results • {w.name}",
                meta=f"{w.session} • {w.term} • {w.exam_type}",
            )
            w.save(update_fields=update_fields)
            transaction.on_commit(lambda: notify_window_status_change(w, previous_status=previous_status))
            return redirect("academic:window-detail", pk=w.pk)

        w.save()
        return redirect("academic:window-detail", pk=w.pk)


class AcademicExamWindowToggleView(AcademicMasterRequiredMixin, View):
    def post(self, request, *args, **kwargs):
        session, term, exam = get_current_context()
        if not (session and term and exam):
            messages.error(request, "Set a current Session, Term and Exam first.")
            return redirect(reverse("academic:window-list"))

        window = get_current_window(create=True, user=request.user)
        previous_status = window.status

        update_fields = ["status", "open_from", "open_to"]

        if window.status == WindowStatus.OPEN:
            window.status = WindowStatus.CLOSED
            window.open_to = timezone.now()
            action = "close"
            flash = "Entry window closed."

            if has_field(ExamWindow, "closed_by"):
                window.closed_by = request.user
                update_fields.append("closed_by")
        else:
            window.status = WindowStatus.OPEN
            window.open_from = timezone.now()
            window.open_to = None
            action = "open"
            flash = "Entry window opened."

            if has_field(ExamWindow, "closed_by"):
                window.closed_by = None
                update_fields.append("closed_by")

        window.save(update_fields=update_fields)
        log_activity(
            request.user,
            action,
            f"{flash} • {window.name}",
            meta=f"{session} • {term} • {exam}",
        )
        messages.success(request, flash)

        transaction.on_commit(lambda: notify_window_status_change(window, previous_status=previous_status))

        return redirect(
            request.META.get("HTTP_REFERER")
            or reverse("academic:window-detail", kwargs={"pk": window.pk})
            or reverse("academic:window-list")
        )


class AcademicExamWindowCloneView(AcademicMasterRequiredMixin, View):
    def post(self, request, pk):
        src = get_object_or_404(ExamWindow, pk=pk)
        with transaction.atomic():
            create_kwargs = dict(
                name=f"{src.name} (Copy)",
                session=src.session,
                term=src.term,
                exam_type=src.exam_type,
                weighting=src.weighting,
                status=WindowStatus.DRAFT,
                open_from=None,
                open_to=None,
            )

            if has_field(ExamWindow, "created_by"):
                create_kwargs["created_by"] = request.user

            w = ExamWindow.objects.create(**create_kwargs)
            w.classes.set(src.classes.all())
            w.subjects.set(src.subjects.all())

            try:
                scope_rows = list(
                    src.scope_rows.all().values("student_class_id", "subject_id", "teacher_id")
                )
                if scope_rows:
                    ExamWindowScope.objects.bulk_create(
                        [
                            ExamWindowScope(
                                window=w,
                                student_class_id=row["student_class_id"],
                                subject_id=row["subject_id"],
                                teacher_id=row["teacher_id"],
                            )
                            for row in scope_rows
                        ]
                    )
            except Exception:
                pass

        messages.success(request, f"Cloned window • {src.name}")
        log_activity(request.user, "draft", f"Cloned exam window • {src.name}")
        return redirect("academic:window-edit", pk=w.pk)




class AcademicWeightingSchemeListView(AcademicMasterRequiredMixin, ListView):
    model = WeightingScheme
    template_name = "academic/weighting_list.html"
    context_object_name = "schemes"
    paginate_by = 20

    def get_queryset(self):
        q = (self.request.GET.get("q") or "").strip()
        active = self.request.GET.get("active")
        exam_id = self.request.GET.get("exam")
        cls_id = self.request.GET.get("class")

        qs = (
            WeightingScheme.objects.select_related("exam_type", "student_class")
            .prefetch_related("components")
        )

        if q:
            qs = qs.filter(
                Q(name__icontains=q)
                | Q(exam_type__name__icontains=q)
                | Q(student_class__name__icontains=q)
            )
        if active in {"0", "1"}:
            qs = qs.filter(is_active=(active == "1"))
        if exam_id:
            qs = qs.filter(exam_type_id=exam_id)
        if cls_id:
            qs = qs.filter(student_class_id=cls_id)

        return qs.annotate(
            components_count=Count("components", distinct=True),
            total_pct=Coalesce(
                Sum("components__weight_pct", output_field=DEC2),
                Value(0, output_field=DEC2),
                output_field=DEC2,
            ),
        ).order_by("exam_type__name", "student_class__name", "name")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        base = WeightingScheme.objects.all()
        ctx.update(
            {
                "q": self.request.GET.get("q", ""),
                "active": self.request.GET.get("active"),
                "exam": self.request.GET.get("exam"),
                "cls": self.request.GET.get("class"),
                "total_count": base.count(),
                "active_count": base.filter(is_active=True).count(),
                "inactive_count": base.filter(is_active=False).count(),
                "exam_types": ExamType.objects.all().order_by("name"),
                "classes": StudentClass.objects.all().order_by("name"),
            }
        )
        return ctx


class AcademicWeightingSchemeCreateView(AcademicMasterRequiredMixin, View):
    template_name = "academic/weighting_form.html"

    def get(self, request):
        return render(
            request,
            self.template_name,
            {
                "form": WeightingSchemeForm(),
                "formset": WeightingComponentFormSet(prefix="comp"),
                "classes": StudentClass.objects.order_by("name"),
            },
        )

    def post(self, request):
        form = WeightingSchemeForm(request.POST)
        formset = WeightingComponentFormSet(request.POST, prefix="comp")
        classes = StudentClass.objects.order_by("name")
        if form.is_valid() and formset.is_valid():
            with transaction.atomic():
                schemes = form.save_to_many(formset)
            messages.success(request, f"Weighting scheme saved for {len(schemes)} class(es).")
            log_activity(request.user, "save", "Created weighting scheme(s)", meta=f"{len(schemes)}")
            return redirect("academic:weighting-list")
        return render(
            request,
            self.template_name,
            {"form": form, "formset": formset, "classes": classes},
        )


class AcademicWeightingSchemeUpdateView(AcademicMasterRequiredMixin, View):
    template_name = "academic/weighting_form.html"

    def get_object(self, pk):
        return get_object_or_404(WeightingScheme, pk=pk)

    def get(self, request, pk):
        scheme = self.get_object(pk)
        return render(
            request,
            self.template_name,
            {
                "form": WeightingSchemeForm(instance=scheme),
                "formset": WeightingComponentFormSet(instance=scheme, prefix="comp"),
                "scheme": scheme,
                "classes": StudentClass.objects.order_by("name"),
            },
        )

    def post(self, request, pk):
        scheme = self.get_object(pk)
        form = WeightingSchemeForm(request.POST, instance=scheme)
        formset = WeightingComponentFormSet(request.POST, instance=scheme, prefix="comp")
        classes = StudentClass.objects.order_by("name")
        if form.is_valid() and formset.is_valid():
            with transaction.atomic():
                form.save_to_many(formset)
            messages.success(request, "Weighting scheme updated.")
            return redirect("academic:weighting-list")
        return render(
            request,
            self.template_name,
            {"form": form, "formset": formset, "scheme": scheme, "classes": classes},
        )


class AcademicWeightingSchemeDeleteView(AcademicMasterRequiredMixin, DeleteView):
    model = WeightingScheme
    template_name = "academic/confirm_delete.html"
    success_url = reverse_lazy("academic:weighting-list")

    def delete(self, request, *args, **kwargs):
        obj = self.get_object()
        messages.success(self.request, f"Deleted weighting scheme • {obj.name}.")
        log_activity(request.user, "delete", f"Deleted weighting scheme • {obj.name}")
        return super().delete(request, *args, **kwargs)


class AcademicTeachingAssignmentListView(AcademicMasterRequiredMixin, ListView):
    model = TeachingAssignment
    template_name = "academic/assign_list.html"
    context_object_name = "assignments"
    paginate_by = None

    def get_queryset(self):
        qs = (
            TeachingAssignment.objects.select_related(
                "staff",
                "user",
                "subject",
                "student_class",
                "session",
                "term",
            )
            .order_by(
                "staff__surname",
                "staff__firstname",
                "student_class__name",
                "subject__name",
            )
        )

        class_id = self.request.GET.get("class")
        subject_id = self.request.GET.get("subject")
        staff_id = self.request.GET.get("staff")
        role = self.request.GET.get("role")
        session_id = self.request.GET.get("session")
        term_id = self.request.GET.get("term")
        active = self.request.GET.get("active")
        window_id = self.request.GET.get("window")

        if class_id:
            qs = qs.filter(student_class_id=class_id)
        if subject_id:
            qs = qs.filter(subject_id=subject_id)
        if staff_id:
            qs = qs.filter(staff_id=staff_id)
        if role:
            qs = qs.filter(role=role)
        if session_id:
            qs = qs.filter(session_id=session_id)
        if term_id:
            qs = qs.filter(term_id=term_id)
        if active in ("true", "false"):
            qs = qs.filter(active=(active == "true"))

        if window_id:
            try:
                win = ExamWindow.objects.get(pk=int(window_id))
                covered_ids = [c.id for c in win.student_classes()]
                if covered_ids:
                    qs = qs.filter(student_class_id__in=covered_ids)
                allowed_subject_ids = set()
                for c in win.student_classes():
                    allowed_subject_ids.update(
                        subjects_for_class(c, window=win).values_list("id", flat=True)
                    )
                if allowed_subject_ids:
                    qs = qs.filter(subject_id__in=allowed_subject_ids)
            except (ExamWindow.DoesNotExist, ValueError):
                pass

        q = (self.request.GET.get("q") or "").strip()
        if q:
            qs = qs.filter(
                Q(subject__name__icontains=q)
                | Q(student_class__name__icontains=q)
                | Q(staff__firstname__icontains=q)
                | Q(staff__surname__icontains=q)
                | Q(user__username__icontains=q)
            )
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            title="Teaching Assignments",
            q=self.request.GET.get("q", ""),
            classes=StudentClass.objects.order_by("name"),
            subjects=Subject.objects.order_by("name"),
            staffs=Staff.objects.order_by("surname", "firstname"),
            windows=ExamWindow.objects.order_by("-open_from", "-created_at")[:20],
        )
        return ctx


class AcademicTeachingAssignmentCreateView(AcademicMasterRequiredMixin, FormView):
    form_class = TeachingAssignmentMultiForm
    template_name = "academic/assign_form.html"
    success_url = reverse_lazy("academic:assign-list")

    def form_valid(self, form):
        created = form.save()
        staff = form.cleaned_data["staff"]
        sclass = form.cleaned_data["student_class"]
        role = form.cleaned_data.get("role")
        sess = form.cleaned_data.get("session")
        term = form.cleaned_data.get("term")
        messages.success(self.request, f"Saved {created} assignment(s) for {staff} in {sclass}.")
        log_activity(
            self.request.user,
            "draft",
            f"Assigned {staff} → {sclass} ({role or '—'})",
            meta=f"Session={sess or '—'} • Term={term or '—'} • Subjects={len(form.cleaned_data['subjects'])}",
        )
        return super().form_valid(form)


class AcademicTeachingAssignmentBulkView(AcademicMasterRequiredMixin, FormView):
    template_name = "academic/assign_bulk.html"
    success_url = reverse_lazy("academic:assign-list")
    RowFormSet = BulkTeachingAssignmentFormSet

    def get(self, request, *args, **kwargs):
        return render(request, self.template_name, {"formset": self.RowFormSet()})

    def post(self, request, *args, **kwargs):
        formset = self.RowFormSet(request.POST)
        if not formset.is_valid():
            return render(request, self.template_name, {"formset": formset})

        created = updated = 0
        with transaction.atomic():
            for form in formset:
                if not form.cleaned_data or form.cleaned_data.get("DELETE"):
                    continue
                cd = form.cleaned_data
                staff = cd["staff"]
                user = cd.get("user") or getattr(staff, "user", None)
                sclass = cd["student_class"]
                subjects = cd["subjects"]
                role = cd.get("role")
                session = cd.get("session")
                term = cd.get("term")
                active = bool(cd.get("active"))
                valid_from = cd.get("valid_from")
                valid_to = cd.get("valid_to")
                note = (cd.get("note") or "")[:255]

                for subj in subjects:
                    _, was_created = TeachingAssignment.objects.update_or_create(
                        staff=staff,
                        student_class=sclass,
                        subject=subj,
                        role=role,
                        session=session,
                        term=term,
                        defaults={
                            "user": user,
                            "active": active,
                            "valid_from": valid_from,
                            "valid_to": valid_to,
                            "note": note,
                        },
                    )
                    created += int(was_created)
                    updated += int(not was_created)

        messages.success(self.request, f"Bulk saved. New: {created}, Updated: {updated}.")
        log_activity(
            self.request.user,
            "draft",
            "Bulk teacher assignments",
            meta=f"created={created} updated={updated}",
        )
        return redirect(self.success_url)


class AcademicTeachingAssignmentDeleteView(AcademicMasterRequiredMixin, DeleteView):
    model = TeachingAssignment
    template_name = "academic/confirm_delete.html"
    success_url = reverse_lazy("academic:assign-list")

    def delete(self, request, *args, **kwargs):
        obj = self.get_object()
        msg = f"Deleted assignment • {obj.staff} → {obj.subject} @ {obj.student_class}"
        messages.success(self.request, msg)
        log_activity(request.user, "draft", msg)
        return super().delete(request, *args, **kwargs)


class AcademicModerationQueueView(AcademicMasterRequiredMixin, ListView):
    model = MarkEntry
    template_name = "academic/moderation_queue.html"
    context_object_name = "entries"
    paginate_by = 50

    def get_queryset(self):
        qs = MarkEntry.objects.filter(status=EntryStatus.SUBMITTED).select_related(
            "window",
            "student",
            "subject",
        )
        if has_field(MarkEntry, "teacher"):
            qs = qs.select_related("teacher")

        current_win = get_current_window(create=False, user=self.request.user)
        window_id = self.request.GET.get("window")
        if window_id:
            qs = qs.filter(window_id=window_id)
        elif current_win:
            qs = qs.filter(window=current_win)

        class_id = self.request.GET.get("class")
        subject_id = self.request.GET.get("subject")
        if class_id:
            qs = qs.filter(student__current_class_id=class_id)
        if subject_id:
            qs = qs.filter(subject_id=subject_id)

        qstr = (self.request.GET.get("q") or "").strip()
        if qstr:
            name_q = Q(subject__name__icontains=qstr) | Q(subject__code__icontains=qstr)
            name_q |= student_name_Q(qstr)
            if has_field(MarkEntry, "teacher"):
                name_q |= (
                    Q(teacher__first_name__icontains=qstr)
                    | Q(teacher__last_name__icontains=qstr)
                    | Q(teacher__username__icontains=qstr)
                )
            qs = qs.filter(name_q)

        if hasattr(MarkEntry, "updated_at"):
            qs = qs.order_by("-updated_at", "-id")
        elif hasattr(MarkEntry, "created_at"):
            qs = qs.order_by("-created_at", "-id")
        else:
            qs = qs.order_by("-id")
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        current_win = get_current_window(create=False, user=self.request.user)
        ctx.update(
            window=current_win,
            windows=ExamWindow.objects.order_by("-open_from", "-id")[:50],
            classes=StudentClass.objects.order_by("name"),
            subjects=Subject.objects.order_by("name"),
            q=(self.request.GET.get("q") or "").strip(),
            selected={
                "window": self.request.GET.get("window") or (current_win.id if current_win else ""),
                "class": self.request.GET.get("class") or "",
                "subject": self.request.GET.get("subject") or "",
            },
        )
        return ctx


class AcademicModerationActionView(AcademicMasterRequiredMixin, View):
    def post(self, request, pk):
        entry = get_object_or_404(
            MarkEntry.objects.select_related("window", "student", "subject"),
            pk=pk,
        )
        action = (request.POST.get("action") or "").lower().strip()
        reason = (request.POST.get("reason") or "").strip()
        moderated_total_raw = (request.POST.get("moderated_total") or "").strip()

        max_score = D(str(PRIMARY_MAX_SCORE))
        moderated_total = None

        if moderated_total_raw:
            try:
                moderated_total = D(moderated_total_raw)
                if moderated_total < 0 or moderated_total > max_score:
                    raise InvalidOperation()
            except Exception:
                messages.error(
                    request,
                    f"Moderated total must be a number between 0 and {max_score}.",
                )
                return redirect(
                    request.META.get(
                        "HTTP_REFERER",
                        safe_reverse("academic:moderation-queue"),
                    )
                )

        with transaction.atomic():
            if action == "approve":
                if moderated_total is not None:
                    entry.moderated_total = moderated_total
                    if reason:
                        entry.moderation_reason = f"Adjusted at approval: {reason}"[:255]
                elif not reason:
                    entry.moderation_reason = ""

                entry.status = EntryStatus.APPROVED
                if has_field(MarkEntry, "approved_by"):
                    entry.approved_by = request.user
                entry.approved_at = timezone.now()

                update_fields = [
                    "status",
                    "approved_at",
                    "moderated_total",
                    "moderation_reason",
                ]
                if has_field(MarkEntry, "approved_by"):
                    update_fields.append("approved_by")
                entry.save(update_fields=update_fields)

                messages.success(request, "Entry approved.")
                log_activity(
                    request.user,
                    "approve",
                    f"Approved: {entry.student} · {entry.subject}",
                    meta=f"Window: {entry.window.name}",
                )

            elif action == "reject":
                entry.status = EntryStatus.REJECTED
                entry.moderation_reason = (reason or "Rejected by Academic Master")[:255]
                entry.save(update_fields=["status", "moderation_reason"])
                messages.warning(request, "Entry rejected.")
                log_activity(
                    request.user,
                    "reject",
                    f"Rejected: {entry.student} · {entry.subject}",
                    meta=f"Window: {entry.window.name}",
                )
            else:
                messages.error(request, "Unknown action.")

        return redirect(
            request.META.get(
                "HTTP_REFERER",
                safe_reverse("academic:moderation-queue"),
            )
        )


class AcademicModerationRejectedView(LoginRequiredMixin, ListView):
    template_name = "academic/moderation_rejected.html"
    context_object_name = "entries"
    paginate_by = 25

    def get_queryset(self):
        qs = MarkEntry.objects.filter(status=EntryStatus.REJECTED).select_related(
            "window",
            "student",
            "subject",
        )
        if has_field(MarkEntry, "teacher"):
            qs = qs.select_related("teacher")

        current_win = get_current_window(create=False, user=self.request.user)
        window_id = self.request.GET.get("window")
        if window_id:
            qs = qs.filter(window_id=window_id)
        elif current_win:
            qs = qs.filter(window=current_win)

        if not user_is_academic_master(self.request.user) and has_field(MarkEntry, "teacher"):
            qs = qs.filter(teacher=self.request.user)

        class_id = self.request.GET.get("class")
        subject_id = self.request.GET.get("subject")
        if class_id:
            qs = qs.filter(student__current_class_id=class_id)
        if subject_id:
            qs = qs.filter(subject_id=subject_id)

        qstr = (self.request.GET.get("q") or "").strip()
        if qstr:
            name_q = Q(subject__name__icontains=qstr) | Q(subject__code__icontains=qstr)
            name_q |= student_name_Q(qstr)
            if has_field(MarkEntry, "teacher"):
                name_q |= (
                    Q(teacher__first_name__icontains=qstr)
                    | Q(teacher__last_name__icontains=qstr)
                    | Q(teacher__username__icontains=qstr)
                )
            qs = qs.filter(name_q)

        if hasattr(MarkEntry, "updated_at"):
            qs = qs.order_by("-updated_at", "-id")
        elif hasattr(MarkEntry, "created_at"):
            qs = qs.order_by("-created_at", "-id")
        else:
            qs = qs.order_by("-id")
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        current_win = get_current_window(create=False, user=self.request.user)
        qs_count = self.get_queryset().count()
        ctx.update(
            window=current_win,
            is_master=user_is_academic_master(self.request.user),
            q=(self.request.GET.get("q") or "").strip(),
            rejected_count=qs_count,
            windows=ExamWindow.objects.order_by("-open_from", "-id")[:50],
            classes=StudentClass.objects.order_by("name"),
            subjects=Subject.objects.order_by("name"),
            selected={
                "window": self.request.GET.get("window") or (current_win.id if current_win else ""),
                "class": self.request.GET.get("class") or "",
                "subject": self.request.GET.get("subject") or "",
            },
        )
        return ctx


class AcademicModerationApproveWindowView(AcademicMasterRequiredMixin, View):
    def post(self, request, window_id=None):
        window = get_object_or_404(
            ExamWindow,
            pk=(window_id or request.POST.get("window") or request.GET.get("window")),
        )
        with transaction.atomic():
            qs = MarkEntry.objects.select_for_update().filter(
                window=window,
                status=EntryStatus.SUBMITTED,
            )
            update_kwargs = dict(
                status=EntryStatus.APPROVED,
                approved_at=timezone.now(),
                moderation_reason="",
            )
            if has_field(MarkEntry, "approved_by"):
                update_kwargs["approved_by_id"] = request.user.id
            updated = qs.update(**update_kwargs)

        log_activity(
            request.user,
            "approve-bulk",
            title="Approved all submissions",
            meta=f"Window: {window.name} • {updated} entries",
        )
        messages.success(
            request,
            f"Approved {updated} submitted entr{'y' if updated == 1 else 'ies'}.",
        )
        return redirect(multi_reverse(["academic:dashboard", "academic:results-index"]) or "/")


class AcademicModerationApproveSelectedView(AcademicMasterRequiredMixin, View):
    def post(self, request):
        ids = request.POST.getlist("ids[]") or request.POST.getlist("ids")
        ids = [int(i) for i in ids if str(i).isdigit()]
        if not ids:
            messages.info(request, "No rows selected.")
            return redirect("academic:moderation-queue")

        q = MarkEntry.objects.filter(pk__in=ids, status=EntryStatus.SUBMITTED)
        n = q.count()
        if not n:
            messages.info(request, "Selected rows are not in SUBMITTED state.")
            return redirect("academic:moderation-queue")

        with transaction.atomic():
            update_kwargs = dict(
                status=EntryStatus.APPROVED,
                approved_at=timezone.now(),
                moderation_reason="",
            )
            if has_field(MarkEntry, "approved_by"):
                update_kwargs["approved_by_id"] = request.user.id
            q.update(**update_kwargs)
        messages.success(request, f"Approved {n} selected entries.")
        log_activity(
            request.user,
            "approve-bulk",
            f"Approved {n} selected entries",
            meta="Moderation queue",
        )
        return redirect("academic:moderation-queue")


def compute_and_publish(window: ExamWindow, user: User) -> Tuple[bool, str]:
    classes = list(window.student_classes()) or list(StudentClass.objects.order_by("name"))
    scale = result_grade_scale_for_window(window)

    entries = (
        MarkEntry.objects.filter(window=window)
        .select_related("student", "subject", "student__current_class")
    )
    by_student_subject: Dict[Tuple[int, int], MarkEntry] = {
        (e.student_id, e.subject_id): e for e in entries
    }

    def combined_total(
        student: Student,
        subject: Subject,
        sclass: StudentClass,
    ) -> Optional[D]:
        scheme = getattr(window, "cross_scheme_for_class", lambda _c: None)(sclass)

        if not scheme:
            me = by_student_subject.get((student.id, subject.id))
            return D(me.final_total()) if me and me.final_total() is not None else None

        total = D("0")
        seen = 0

        for comp in scheme.components.all():
            if comp.source_exam_type_id == window.exam_type_id:
                me = by_student_subject.get((student.id, subject.id))
                score = me.final_total() if me else None
            else:
                src_window = None
                finder = getattr(window, "find_source_window", None)
                if callable(finder):
                    src_window = window.find_source_window(
                        source_exam_type=comp.source_exam_type,
                        student_class=sclass,
                        subject=subject,
                        prefer_same_term=scheme.prefer_same_term,
                    )

                if not src_window:
                    score = None
                else:
                    me2 = MarkEntry.objects.filter(
                        window=src_window,
                        student=student,
                        subject=subject,
                    ).first()
                    score = me2.final_total() if me2 else None

            if score is None:
                if scheme.require_all_components:
                    return None
                continue

            seen += 1
            total += D(score) * (D(comp.weight_pct) / HUND)

        return q2(total) if seen else None

    with transaction.atomic():
        ResultSubjectAggregate.objects.filter(aggregate__window=window).delete()
        ResultAggregate.objects.filter(window=window).delete()

        aggs: List[ResultAggregate] = []

        for sclass in classes:
            class_subjects = list(subjects_for_class(sclass, window=window))
            if not class_subjects:
                class_subjects = list(Subject.objects.order_by("name"))

            students_qs = result_students_for_window_and_class(window, sclass)

            for stu in students_qs:
                per_subj = []
                total_points = D("0")

                for subj in class_subjects:
                    studies = result_student_studies_subject(
                        student=stu,
                        session=window.session,
                        student_class=sclass,
                        subject=subj,
                    )
                    if not studies:
                        continue

                    tot = combined_total(stu, subj, sclass)
                    if tot is None:
                        continue

                    letter, points, _ = grade_for_score(D(tot), scale=scale)
                    per_subj.append((subj, D(tot), letter, D(points)))
                    total_points += D(points)

                if not per_subj:
                    continue

                total_score = q2(sum((t for _, t, _, _ in per_subj), D("0")))
                subject_count = len(per_subj)
                overall_avg = q2(total_score / D(subject_count))
                letter, _pts, remark = grade_for_score(overall_avg, scale=scale)

                agg = ResultAggregate.objects.create(
                    window=window,
                    student=stu,
                    subject_count=subject_count,
                    total_score=total_score,
                    overall_average=overall_avg,
                    total_points=q2(total_points),
                    final_letter=letter,
                    remarks=remark or "",
                )

                for subj, tot, ltr, pts in per_subj:
                    ResultSubjectAggregate.objects.create(
                        aggregate=agg,
                        subject=subj,
                        total=q2(tot),
                        letter=ltr,
                        points=q2(pts),
                    )

                aggs.append(agg)

        for c in classes:
            class_aggs = [a for a in aggs if a.student.current_class_id == c.id]
            class_aggs.sort(
                key=lambda x: (
                    x.overall_average or QZERO,
                    x.total_score or QZERO,
                ),
                reverse=True,
            )

            rank = 0
            last = None
            for a in class_aggs:
                key = (a.overall_average, a.total_score)
                if key != last:
                    rank += 1
                    last = key
                a.position_in_class = rank
                a.save(update_fields=["position_in_class"])

    return True, "OK"


class AcademicResultsIndexView(LoginRequiredMixin, TemplateView):
    template_name = "academic/results_index.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)

        try:
            current_window = get_current_window(create=False, user=self.request.user)
        except TypeError:
            current_window = get_current_window(create=False)

        current_id = getattr(current_window, "id", None)
        is_master = user_is_academic_master(self.request.user)

        published = (
            ResultAggregate.objects.select_related(
                "window",
                "student__current_class",
                "window__exam_type",
            )
            .values(
                "window_id",
                "window__name",
                "window__exam_type__name",
                "student__current_class_id",
                "student__current_class__name",
            )
            .annotate(n=Count("id"), avg=Avg("overall_average"))
            .order_by("window__exam_type__name", "student__current_class__name")
        )

        groups: Dict[int, dict] = {}
        for r in published:
            g = groups.setdefault(
                r["window_id"],
                {
                    "window_id": r["window_id"],
                    "window_name": r["window__name"],
                    "exam_type": r["window__exam_type__name"],
                    "is_current": (current_id == r["window_id"]),
                    "classes": [],
                },
            )
            g["classes"].append(
                {
                    "class_id": r["student__current_class_id"],
                    "class_name": r["student__current_class__name"],
                    "count": r["n"],
                    "avg": float(r["avg"] or 0),
                    "view_url": reverse(
                        "academic:class-results",
                        kwargs={
                            "window_id": r["window_id"],
                            "class_id": r["student__current_class_id"],
                        },
                    ),
                }
            )

        pending_classes = []
        if current_window:
            stats = (
                MarkEntry.objects.filter(window=current_window)
                .values(
                    "student__current_class_id",
                    "student__current_class__name",
                )
                .annotate(
                    submitted=Count("id", filter=Q(status=EntryStatus.SUBMITTED)),
                    approved=Count("id", filter=Q(status=EntryStatus.APPROVED)),
                    rejected=Count("id", filter=Q(status=EntryStatus.REJECTED)),
                )
                .order_by("student__current_class__name")
            )
            for s in stats:
                if s["submitted"] > 0 or s["rejected"] > 0:
                    cls_id = s["student__current_class_id"]
                    pending_classes.append(
                        {
                            "class_id": cls_id,
                            "class_name": s["student__current_class__name"],
                            "submitted": s["submitted"],
                            "approved": s["approved"],
                            "rejected": s["rejected"],
                            "approve_url": reverse(
                                "academic:approve-class",
                                kwargs={
                                    "window_id": current_window.id,
                                    "class_id": cls_id,
                                },
                            ),
                        }
                    )

        approved_in_window = (
            MarkEntry.objects.filter(window=current_window, status=EntryStatus.APPROVED).count()
            if current_window
            else 0
        )

        ctx.update(
            groups=groups,
            exam_window=current_window,
            is_master=is_master,
            pending_classes=pending_classes,
            approved_in_window=approved_in_window,
            can_publish=bool(
                is_master
                and current_window
                and approved_in_window
                and current_window.status != WindowStatus.PUBLISHED
            ),
            publish_post_url=(
                safe_reverse("academic:window-status", pk=current_window.id)
                if current_window
                else ""
            ),
            approve_window_url=(
                multi_reverse(
                    [
                        "academic:results-approve-window",
                        "academic:approve-window",
                        "academic:moderation-approve-window",
                    ],
                    pk=getattr(current_window, "id", None),
                )
                if current_window
                else ""
            ),
            moderation_queue_url=safe_reverse("academic:moderation-queue"),
            moderation_rejected_url=safe_reverse("academic:moderation-rejected"),
        )
        return ctx


class AcademicApproveWindowEntriesView(AcademicMasterRequiredMixin, View):
    def post(self, request, pk):
        window = get_object_or_404(ExamWindow, pk=pk)
        q = MarkEntry.objects.filter(window=window, status=EntryStatus.SUBMITTED)
        n = q.count()
        if not n:
            messages.info(request, "No submitted entries to approve.")
            return redirect("academic:results-index")
        with transaction.atomic():
            update_kwargs = dict(
                status=EntryStatus.APPROVED,
                approved_at=timezone.now(),
                moderation_reason="",
            )
            if has_field(MarkEntry, "approved_by"):
                update_kwargs["approved_by_id"] = request.user.id
            q.update(**update_kwargs)
        messages.success(request, f"Approved {n} entries for {window.name}.")
        log_activity(
            request.user,
            "approve-bulk",
            f"Approved {n} entries",
            meta=f"Window: {window.name}",
        )
        return redirect("academic:results-index")


class AcademicApproveClassEntriesView(AcademicMasterRequiredMixin, View):
    def post(self, request, window_id, class_id):
        window = get_object_or_404(ExamWindow, pk=window_id)
        q = MarkEntry.objects.filter(
            window=window,
            student__current_class_id=class_id,
            status=EntryStatus.SUBMITTED,
        )
        subject_id = request.POST.get("subject")
        if subject_id and subject_id.isdigit():
            q = q.filter(subject_id=int(subject_id))

        n = q.count()
        if not n:
            messages.info(request, "No submitted entries for that class/subject.")
            return redirect("academic:results-index")

        with transaction.atomic():
            update_kwargs = dict(
                status=EntryStatus.APPROVED,
                approved_at=timezone.now(),
                moderation_reason="",
            )
            if has_field(MarkEntry, "approved_by"):
                update_kwargs["approved_by_id"] = request.user.id
            q.update(**update_kwargs)

        messages.success(request, f"Approved {n} entries.")
        log_activity(
            request.user,
            "approve-bulk",
            f"Approved {n} entries",
            meta=f"Window: {window.name} • class {class_id}" + (f" • subject {subject_id}" if subject_id else ""),
        )
        return redirect("academic:results-index")



# ============================================================
# Results views + combined views + mark entry views
# imports zake tayari zipo juu ya file
# ============================================================

def _student_name_parts(stu) -> tuple[str, str, str]:
    first = (
        getattr(stu, "firstname", None)
        or getattr(stu, "first_name", None)
        or ""
    )
    middle = getattr(stu, "middle_name", None) or ""
    last = (
        getattr(stu, "surname", None)
        or getattr(stu, "last_name", None)
        or ""
    )
    return str(first).strip(), str(middle).strip(), str(last).strip()


def _student_full_name(stu) -> str:
    first, middle, last = _student_name_parts(stu)
    parts = [p for p in (first, middle, last) if p]
    return " ".join(parts) or f"Student #{getattr(stu, 'id', '')}"


def _student_order_fields(prefix: str = "") -> list[str]:
    fields = []
    for f in ("surname", "last_name", "firstname", "first_name", "middle_name"):
        if has_field(Student, f):
            fields.append(f"{prefix}{f}")
    return fields or [f"{prefix}id"]


def _active_students_for_class(student_class: StudentClass):
    qs = Student.objects.filter(current_class=student_class)
    if has_field(Student, "current_status"):
        qs = qs.filter(current_status="active")
    if has_field(Student, "completed"):
        qs = qs.filter(completed=False)
    return qs


def _student_display_name(stu: Student) -> str:
    return _student_full_name(stu)


def _order_fields_for_student() -> list[str]:
    return _student_order_fields()


def _ct_report_select_related_fields() -> list[str]:
    if StudentClosingReport is None:
        return []
    fields = []
    for f in ("student", "student_class", "class_teacher_assignment", "class_teacher"):
        if has_field(StudentClosingReport, f):
            fields.append(f)
    return fields


class AcademicClassResultsView(LoginRequiredMixin, TemplateView):
    template_name = "academic/class_result.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)

        window = get_object_or_404(ExamWindow, pk=kwargs["window_id"])
        student_class = get_object_or_404(StudentClass, pk=kwargs["class_id"])

        aggregate_order = []
        if has_field(ResultAggregate, "position_in_class"):
            aggregate_order.append("position_in_class")
        aggregate_order.extend(_student_order_fields("student__"))
        if "student_id" not in aggregate_order:
            aggregate_order.append("student_id")

        aggregates = list(
            ResultAggregate.objects.filter(
                window=window,
                student__current_class_id=student_class.id,
            )
            .select_related("student")
            .order_by(*aggregate_order)
        )

        subject_rows = list(
            ResultSubjectAggregate.objects.filter(aggregate__in=aggregates)
            .select_related("aggregate", "subject")
            .order_by("subject__name", "aggregate_id")
        )

        subject_ids: list[int] = []
        seen_subjects: set[int] = set()
        for row in subject_rows:
            if row.subject_id not in seen_subjects:
                seen_subjects.add(row.subject_id)
                subject_ids.append(row.subject_id)

        subjects = list(Subject.objects.filter(id__in=subject_ids).order_by("name"))

        by_aggregate: dict[int, dict[int, ResultSubjectAggregate]] = defaultdict(dict)
        for sr in subject_rows:
            by_aggregate[sr.aggregate_id][sr.subject_id] = sr

        rows = []
        subject_totals_map = {s.id: D("0.00") for s in subjects}
        class_total = D("0.00")

        for agg in aggregates:
            score_cells = []
            row_total = D("0.00")
            counted_subjects = 0

            per_subject = by_aggregate.get(agg.id, {})
            first_name, _middle_name, last_name = _student_name_parts(agg.student)
            full_name = _student_full_name(agg.student)

            for subj in subjects:
                sr = per_subject.get(subj.id)
                if sr:
                    score_val = q2(sr.total or 0)
                    row_total += score_val
                    subject_totals_map[subj.id] += score_val
                    counted_subjects += 1
                    score_cells.append(
                        {
                            "score": score_val,
                            "letter": (sr.letter or "").upper(),
                        }
                    )
                else:
                    score_cells.append(None)

            avg_val = agg.overall_average
            if avg_val is None:
                avg_val = q2(row_total / D(counted_subjects)) if counted_subjects else D("0.00")
            else:
                avg_val = q2(avg_val)

            row_total = q2(row_total)
            class_total += row_total

            rows.append(
                {
                    "student": agg.student,
                    "name_full": full_name,
                    "name_first": first_name or full_name,
                    "name_last": last_name or first_name or full_name,
                    "sex": sex_letter(agg.student),
                    "scores": score_cells,
                    "total": row_total,
                    "average": avg_val,
                    "letter": (agg.final_letter or "").upper(),
                    "position": agg.position_in_class or "",
                    "remarks": agg.remarks or "",
                }
            )

        rows.sort(
            key=lambda r: (
                r["position"] if r["position"] not in ("", None) else 999999,
                -(r["average"] or D("0.00")),
                -(r["total"] or D("0.00")),
            )
        )

        summary_count = len(rows)
        summary_class_avg = (
            q2(sum((r["average"] for r in rows), D("0.00")) / D(summary_count))
            if summary_count
            else D("0.00")
        )

        ranked = sorted(rows, key=lambda r: (r["average"], r["total"]), reverse=True)

        gender_male = sum(1 for r in rows if (r.get("sex") or "").upper() == "M")
        gender_female = sum(1 for r in rows if (r.get("sex") or "").upper() == "F")

        summary = {
            "count": summary_count,
            "class_avg": summary_class_avg,
            "top_student_name": ranked[0]["name_full"] if ranked else "",
            "top_avg": ranked[0]["average"] if ranked else D("0.00"),
            "gender": {
                "male": gender_male,
                "female": gender_female,
            },
        }

        subject_totals = [q2(subject_totals_map[s.id]) for s in subjects]

        ctx.update(
            window=window,
            student_class=student_class,
            subjects=subjects,
            rows=rows,
            subject_totals=subject_totals,
            class_total=q2(class_total),
            summary=summary,
        )
        return ctx


class AcademicStudentResultDetailView(LoginRequiredMixin, TemplateView):
    template_name = "academic/student_result_detail.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)

        window = get_object_or_404(ExamWindow, pk=self.kwargs["window_id"])
        student = get_object_or_404(Student, pk=self.kwargs["student_id"])

        aggregate = get_object_or_404(
            ResultAggregate.objects.select_related(
                "window",
                "student",
                "student__current_class",
            ),
            window=window,
            student=student,
        )

        student_class = (
            getattr(aggregate.student, "current_class", None)
            or getattr(student, "current_class", None)
        )

        subject_rows_qs = (
            ResultSubjectAggregate.objects.filter(aggregate=aggregate)
            .select_related("subject")
            .order_by("subject__name")
        )

        subject_rows = []
        passed_count = 0
        failed_count = 0
        computed_total_score = D("0.00")
        computed_total_points = D("0.00")
        counted_subjects = 0

        for row in subject_rows_qs:
            letter = (row.letter or "").upper()
            score = q2(row.total or 0)
            points = q2(row.points or 0)

            counted_subjects += 1
            computed_total_score += score
            computed_total_points += points

            if letter and letter in pass_letters():
                passed_count += 1
            elif letter:
                failed_count += 1

            subject_rows.append(
                {
                    "subject": row.subject,
                    "score": score,
                    "letter": letter,
                    "points": points,
                    "status": result_status_label(letter),
                }
            )

        computed_total_score = q2(computed_total_score)
        computed_total_points = q2(computed_total_points)

        computed_average = (
            q2(computed_total_score / D(counted_subjects))
            if counted_subjects
            else D("0.00")
        )

        agg_total_score = getattr(aggregate, "total_score", None)
        agg_average = getattr(aggregate, "overall_average", None)
        agg_total_points = getattr(aggregate, "total_points", None)
        agg_letter = (getattr(aggregate, "final_letter", "") or "").upper()
        agg_remark = (getattr(aggregate, "remarks", "") or "").strip()
        agg_subject_count = getattr(aggregate, "subject_count", None)

        final_total_score = q2(
            agg_total_score if agg_total_score is not None else computed_total_score
        )
        final_average = q2(
            agg_average if agg_average is not None else computed_average
        )
        final_total_points = q2(
            agg_total_points if agg_total_points is not None else computed_total_points
        )
        final_subject_count = int(agg_subject_count or counted_subjects or 0)

        if not agg_letter and counted_subjects > 0:
            agg_letter, _pts, derived_remark = grade_for_score(final_average)
        else:
            derived_remark = result_status_label(agg_letter)

        final_remark = agg_remark or derived_remark or result_status_label(agg_letter)

        class_size = 0
        class_teacher = None
        back_url = safe_reverse("academic:results-index")
        top_students = []
        class_average = D("0.00")
        class_top_average = D("0.00")
        performance_delta = D("0.00")

        if student_class:
            class_order = []
            if has_field(ResultAggregate, "position_in_class"):
                class_order.append("position_in_class")
            class_order.extend(["-overall_average", "-total_score"])
            class_order.extend(_student_order_fields("student__"))
            if "student_id" not in class_order:
                class_order.append("student_id")

            class_qs = (
                ResultAggregate.objects.filter(
                    window=window,
                    student__current_class=student_class,
                )
                .select_related("student")
                .order_by(*class_order)
            )

            class_size = class_qs.count()

            try:
                class_teacher = result_class_teacher_staff_for_window_class(
                    window=window,
                    student_class=student_class,
                )
            except Exception:
                class_teacher = None

            back_url = safe_reverse(
                "academic:class-results",
                window_id=window.id,
                class_id=student_class.id,
            )

            class_avg_raw = class_qs.aggregate(avg=Avg("overall_average")).get("avg")
            class_average = q2(class_avg_raw or 0)

            top_agg = class_qs.first()
            if top_agg and getattr(top_agg, "overall_average", None) is not None:
                class_top_average = q2(top_agg.overall_average or 0)

            performance_delta = q2(final_average - class_average)

            for a in class_qs[:5]:
                leader_avg = q2(getattr(a, "overall_average", None) or 0)
                top_students.append(
                    {
                        "name": _student_full_name(a.student),
                        "position": a.position_in_class or "—",
                        "average": leader_avg,
                        "is_current": a.student_id == student.id,
                        "letter": (getattr(a, "final_letter", "") or "").upper(),
                    }
                )

        pass_rate = (
            q2((D(passed_count) / D(final_subject_count)) * D("100"))
            if final_subject_count
            else D("0.00")
        )

        summary = {
            "position": aggregate.position_in_class,
            "class_size": class_size,
            "subject_count": final_subject_count,
            "total_score": final_total_score,
            "average": final_average,
            "total_points": final_total_points,
            "letter": agg_letter,
            "remark": final_remark,
            "passed_count": passed_count,
            "failed_count": failed_count,
            "pass_rate": pass_rate,
            "class_average": class_average,
            "class_top_average": class_top_average,
            "performance_delta": performance_delta,
        }

        ctx.update(
            window=window,
            student=student,
            student_name=_student_full_name(student),
            student_class=student_class,
            aggregate=aggregate,
            summary=summary,
            subject_rows=subject_rows,
            class_teacher=class_teacher,
            top_students=top_students,
            back_url=back_url,
        )
        return ctx


class AcademicCombinedResultsIndexView(LoginRequiredMixin, TemplateView):
    template_name = "academic/combined_index.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        session, term, _ = get_current_context()
        is_master = user_is_academic_master(self.request.user)

        schemes = (
            CrossWindowScheme.objects.select_related("target_exam_type", "student_class")
            .filter(is_active=True)
            .order_by("target_exam_type__name", "student_class__name", "name")
        )

        if is_master:
            base_classes = StudentClass.objects.order_by("name")
        else:
            ta_classes = (
                ta_qs_for_user(self.request.user)
                .values_list("student_class_id", flat=True)
                .distinct()
            )
            base_classes = StudentClass.objects.filter(id__in=ta_classes).order_by("name")

        groups = []
        for sch in schemes:
            if sch.student_class:
                classes = [sch.student_class]
                if not is_master and not base_classes.filter(pk=sch.student_class_id).exists():
                    continue
            else:
                classes = list(base_classes)

            exam_type_ids = list(sch.components.values_list("source_exam_type_id", flat=True))

            data_qs = MarkEntry.objects.filter(window__session=session)
            if exam_type_ids:
                data_qs = data_qs.filter(window__exam_type_id__in=exam_type_ids)
            if sch.prefer_same_term and term:
                data_qs = data_qs.filter(window__term=term)

            per_class_counts = {
                row["student__current_class_id"]: row["n"]
                for row in data_qs.values("student__current_class_id").annotate(n=Count("id"))
            }

            rows = []
            for c in classes:
                rows.append(
                    {
                        "class_id": c.id,
                        "class_name": c.name,
                        "count": per_class_counts.get(c.id, 0),
                        "view_url": safe_reverse(
                            "academic:combined-class",
                            scheme_id=sch.id,
                            class_id=c.id,
                        ),
                    }
                )

            groups.append({"scheme": sch, "class_rows": rows})

        ctx.update(
            schemes=schemes,
            groups=groups,
            session=session,
            term=term,
            is_master=is_master,
        )
        return ctx


@dataclass(frozen=True)
class _Cell:
    label: str
    show: Optional[D]
    raw: Optional[D]
    absent: bool
    excused: bool
    missing: bool


class AcademicCombinedClassResultsView(LoginRequiredMixin, View):
    template_name = "academic/combined_result.html"

    def _pinned_or_latest_window(
        self,
        comp: CrossWindowComponent,
        sclass: StudentClass,
        session_id: Optional[int],
        term_id: Optional[int],
    ) -> Optional[ExamWindow]:
        w = getattr(comp, "window", None)
        if w:
            return w

        qs = ExamWindow.objects.filter(exam_type=comp.source_exam_type).order_by("-open_from", "-id")
        if session_id:
            qs = qs.filter(Q(session_id=session_id) | Q(session__isnull=True))
        if term_id:
            qs = qs.filter(Q(term_id=term_id) | Q(term__isnull=True))

        for cand in qs:
            try:
                if cand.covers_class(sclass):
                    return cand
            except Exception:
                pass
        return None

    def _display_value(self, e: Optional[MarkEntry]) -> Tuple[Optional[D], bool, bool, bool]:
        if e is None:
            return (None, False, False, True)
        if e.absent:
            return (None, True, False, False)
        if e.excused:
            return (None, False, True, False)

        v = e.moderated_total if e.moderated_total is not None else e.raw_total
        if v is None:
            return (None, False, False, False)

        try:
            return (q0(D(v)), False, False, False)
        except Exception:
            return (None, False, False, False)

    def _final_numeric(self, e: Optional[MarkEntry]) -> Optional[D]:
        if e is None or e.absent or e.excused:
            return None
        v = e.final_total()
        try:
            return D(v) if v is not None else None
        except Exception:
            return None

    def _resolve_scale(
        self,
        *,
        session_id: Optional[int],
        term_id: Optional[int],
    ) -> Optional[GradeScale]:
        qs = GradeScale.objects.all()
        if session_id:
            qs = qs.filter(Q(session_id=session_id) | Q(session__isnull=True))
        if term_id:
            qs = qs.filter(Q(term_id=term_id) | Q(term__isnull=True))
        return qs.order_by("-is_default").first()

    def get(self, request, scheme_id: Optional[int], class_id: int):
        sclass = get_object_or_404(StudentClass, pk=class_id)
        scheme = (
            CrossWindowScheme.objects.select_related("target_exam_type", "student_class")
            .filter(Q(pk=scheme_id) & Q(is_active=True))
            .first()
        )

        if not scheme:
            return render(
                request,
                self.template_name,
                {
                    "scheme": None,
                    "student_class": sclass,
                    "components": [],
                    "subjects": [],
                    "rows": [],
                    "subject_totals": [],
                    "class_total": D("0.0"),
                    "class_avg": D("0.0"),
                    "pass_rate": D("0.0"),
                    "per_subject_cols": 1,
                    "empty_colspan": 9,
                    "components_count": 0,
                    "subjects_count": 0,
                    "students_count": 0,
                    "summary": {
                        "subj_avgs": [],
                        "grade_hist": {"A": 0, "B": 0, "C": 0, "D": 0, "F": 0},
                        "gender": {"male": 0, "female": 0},
                    },
                    "top_students": [],
                    "bottom_students": [],
                    "selected": {"session": None, "term": None},
                    "print_header": {
                        "school_title": (
                            getattr(settings, "SCHOOL_TITLE", None)
                            or getattr(settings, "SITE_NAME", None)
                            or "SCHOOL"
                        ).upper(),
                        "class_line": f"{sclass.name.upper()} EXAMINATIONS",
                        "date_line": timezone.localdate().strftime("%B %Y").upper() + ",",
                    },
                },
            )

        session_id = int(request.GET["session"]) if request.GET.get("session", "").isdigit() else None
        term_id = int(request.GET["term"]) if request.GET.get("term", "").isdigit() else None

        components = list(scheme.components.all().order_by("id"))
        comp_windows: Dict[int, Optional[ExamWindow]] = {
            comp.id: self._pinned_or_latest_window(comp, sclass, session_id, term_id)
            for comp in components
        }
        for comp in components:
            object.__setattr__(comp, "resolved_window", comp_windows.get(comp.id))

        students = list(
            _active_students_for_class(sclass).order_by(*_student_order_fields())
        )

        all_subject_ids: set[int] = set()
        for w in comp_windows.values():
            if not w:
                continue
            try:
                all_subject_ids.update(subjects_for_class(sclass, window=w).values_list("id", flat=True))
            except Exception:
                pass

        subjects = (
            list(Subject.objects.filter(id__in=all_subject_ids).order_by("name"))
            if all_subject_ids
            else list(subjects_for_class(sclass).order_by("name"))
        )
        if not subjects:
            subjects = list(Subject.objects.order_by("name"))

        window_ids = [w.id for w in comp_windows.values() if w]
        bucket: Dict[Tuple[int, int, int], MarkEntry] = {}
        if window_ids:
            for e in MarkEntry.objects.filter(window_id__in=window_ids).only(
                "window_id",
                "student_id",
                "subject_id",
                "absent",
                "excused",
                "raw_total",
                "moderated_total",
            ):
                bucket[(e.window_id, e.student_id, e.subject_id)] = e

        scale = self._resolve_scale(session_id=session_id, term_id=term_id)
        rows = []
        subj_totals = {s.id: D("0") for s in subjects}
        class_total = D("0")

        base_session = None
        if session_id:
            base_session = next(
                (w.session for w in comp_windows.values() if w and w.session_id == session_id),
                None,
            )
        if not base_session:
            base_session = next((w.session for w in comp_windows.values() if w), None)

        for stu in students:
            per_subj = []
            grand = D("0")
            counted_subjects = 0

            for subj in subjects:
                if base_session:
                    try:
                        if not result_student_studies_subject(
                            student=stu,
                            session=base_session,
                            student_class=sclass,
                            subject=subj,
                        ):
                            continue
                    except Exception:
                        pass

                cells: List[_Cell] = []
                weighted = D("0")
                seen_any = False
                invalid = False

                for comp in components:
                    w = comp_windows.get(comp.id)
                    e = bucket.get((w.id, stu.id, subj.id)) if w else None

                    show, ab, ex, miss = self._display_value(e)
                    cells.append(
                        _Cell(
                            label=comp.label or comp.source_exam_type.name,
                            show=show,
                            raw=(D(e.raw_total) if (e and e.raw_total is not None) else None),
                            absent=ab,
                            excused=ex,
                            missing=miss,
                        )
                    )

                    fv = self._final_numeric(e)
                    if fv is None:
                        if scheme.require_all_components:
                            invalid = True
                    else:
                        seen_any = True
                        weighted += fv * (D(comp.weight_pct or 0) / HUND)

                if not seen_any or invalid:
                    sj_total = None
                else:
                    sj_total = q1(weighted)

                per_subj.append({"subject": subj, "cells": cells, "total": sj_total})

                if sj_total is not None:
                    subj_totals[subj.id] += sj_total
                    grand += sj_total
                    counted_subjects += 1

            avg = q1(grand / D(counted_subjects)) if counted_subjects else D("0")
            letter, pts, _remark = grade_for_score(avg, scale=scale)

            rows.append(
                {
                    "student": stu,
                    "student_name": _student_full_name(stu),
                    "sex": sex_letter(stu),
                    "subjects": per_subj,
                    "total_all": q1(grand),
                    "avg": q1(avg),
                    "grade_letter": (letter or "").upper(),
                    "gpa_points": D(pts or 0),
                }
            )
            class_total += grand

        rows.sort(key=lambda r: (r["avg"], r["total_all"]), reverse=True)
        pos = 0
        last = None
        for r in rows:
            key = (r["avg"], r["total_all"])
            if key != last:
                pos += 1
                last = key
            r["position"] = pos

        subject_totals_list = [q1(subj_totals[s.id]) for s in subjects]
        per_subject_cols = len(components) + 1
        empty_colspan = 3 + (len(subjects) * per_subject_cols) + 5

        def _sum_field(field: str) -> D:
            return sum((r[field] for r in rows), D("0"))

        class_avg = q1(_sum_field("avg") / D(len(rows))) if rows else D("0")
        passes = sum(1 for r in rows if (r.get("grade_letter") or "").upper() in ("A", "B", "C"))
        pass_rate = q1(D(passes) / D(len(rows) or 1) * D("100"))

        by_avg_desc = sorted(rows, key=lambda r: r["avg"], reverse=True)
        top_students = [
            {"name": r["student_name"], "avg": float(r["avg"])}
            for r in by_avg_desc[:5]
        ]
        bottom_students = [
            {"name": r["student_name"], "avg": float(r["avg"])}
            for r in by_avg_desc[-5:]
        ]

        subj_avgs = [
            {"label": s.name, "value": float(q1(subj_totals[s.id] / D(len(rows) or 1)))}
            for s in subjects
        ]

        grade_hist = {"A": 0, "B": 0, "C": 0, "D": 0, "F": 0}
        for r in rows:
            gl = (r.get("grade_letter") or "").upper()
            if gl in grade_hist:
                grade_hist[gl] += 1

        first_w = next((w for w in comp_windows.values() if w), None)
        when_str = (
            first_w.open_from.strftime("%B %Y")
            if (first_w and getattr(first_w, "open_from", None))
            else timezone.localdate().strftime("%B %Y")
        )

        exam_name = (
            scheme.target_exam_type.name
            if scheme.target_exam_type
            else "Examinations"
        ).upper()

        print_header = {
            "school_title": (
                getattr(settings, "SCHOOL_TITLE", None)
                or getattr(settings, "SITE_NAME", None)
                or "SCHOOL"
            ).upper(),
            "class_line": f"{sclass.name.upper()} {exam_name} EXAMINATIONS",
            "date_line": when_str.upper() + ",",
        }

        return render(
            request,
            self.template_name,
            {
                "scheme": scheme,
                "student_class": sclass,
                "components": components,
                "subjects": subjects,
                "rows": rows,
                "subject_totals": subject_totals_list,
                "class_total": q1(class_total),
                "class_avg": class_avg,
                "pass_rate": pass_rate,
                "per_subject_cols": per_subject_cols,
                "empty_colspan": empty_colspan,
                "components_count": len(components),
                "subjects_count": len(subjects),
                "students_count": len(rows),
                "top_students": top_students,
                "bottom_students": bottom_students,
                "summary": {
                    "subj_avgs": subj_avgs,
                    "grade_hist": grade_hist,
                    "gender": {
                        "male": sum(1 for r in rows if r["sex"] == "M"),
                        "female": sum(1 for r in rows if r["sex"] == "F"),
                    },
                },
                "selected": {"session": session_id, "term": term_id},
                "print_header": print_header,
            },
        )


class AcademicMarkEntrySelectView(LoginRequiredMixin, FormView):
    form_class = MarkEntrySelectForm
    template_name = "academic/entry_select.html"

    def _restrict_subjects_for_window_class(self, form):
        data = form.data or {}

        win_raw = data.get("window") or data.get("window_id") or ""
        cls_raw = data.get("student_class") or data.get("student_class_id") or ""

        try:
            window_id = int(win_raw)
        except (TypeError, ValueError):
            window_id = 0

        try:
            class_id = int(cls_raw)
        except (TypeError, ValueError):
            class_id = 0

        if not class_id or "subjects" not in form.fields:
            return

        sclass = StudentClass.objects.filter(pk=class_id).first()
        if not sclass:
            return

        window = ExamWindow.objects.filter(pk=window_id).first() if window_id else None
        qs = subjects_for_class(sclass, window=window)

        if not user_is_academic_master(self.request.user):
            ta_qs = ta_qs_for_user_window(self.request.user, window).filter(student_class=sclass)
            qs = qs.filter(pk__in=ta_qs.values_list("subject_id", flat=True))

        form.fields["subjects"].queryset = qs.order_by("name")

    def get_initial(self):
        initial = super().get_initial()
        try:
            w = get_current_window(create=False, user=self.request.user)
        except TypeError:
            w = get_current_window(create=False)
        if w:
            initial["window"] = w
        return initial

    def get(self, request, *args, **kwargs):
        form = self.form_class(
            user=request.user,
            data=request.GET or None,
            initial=self.get_initial(),
        )
        self._restrict_subjects_for_window_class(form)
        return render(request, self.template_name, {"form": form})

    def get_form_kwargs(self):
        kw = super().get_form_kwargs()
        kw["user"] = self.request.user
        return kw

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        form.user = self.request.user
        self._restrict_subjects_for_window_class(form)
        return form

    def form_valid(self, form):
        window = form.cleaned_data["window"]
        sclass = form.cleaned_data["student_class"]
        subjects = list(form.cleaned_data["subjects"])

        if not subjects:
            form.add_error("subjects", "Pick at least one subject.")
            return self.form_invalid(form)

        first = subjects[0]
        ids = ",".join(str(s.id) for s in subjects)
        url = (
            reverse(
                "academic:entry-grid",
                kwargs={
                    "window_id": window.id,
                    "class_id": sclass.id,
                    "subject_id": first.id,
                },
            )
            + f"?subjects={ids}"
        )
        return redirect(url)


class AcademicMarkEntryGridView(LoginRequiredMixin, TemplateView):
    template_name = "academic/entry_grid.html"

    def _check_permission(self, user, window, sclass, subject) -> bool:
        if not window_covers_class_subject(window, sclass, subject):
            return False
        if user_is_academic_master(user):
            return True
        return ta_qs_for_user_window(user, window).filter(
            student_class=sclass,
            subject=subject,
        ).exists()

    def _fallback_mark_entry_initial(
        self,
        *,
        window: ExamWindow,
        sclass: StudentClass,
        subject: Subject,
    ) -> list[dict]:
        try:
            students = result_students_for_marks_grid(window, sclass, subject)
        except Exception:
            students = _active_students_for_class(sclass).order_by(*_order_fields_for_student())

        existing = {
            e.student_id: e
            for e in MarkEntry.objects.filter(
                window=window,
                subject=subject,
                student__in=students,
            ).only("id", "student_id", "raw_total", "absent", "excused", "status")
        }

        rows = []
        for stu in students:
            e = existing.get(stu.id)
            rows.append(
                {
                    "entry_id": getattr(e, "id", None),
                    "student_id": stu.id,
                    "student_label": _student_display_name(stu),
                    "raw_total": getattr(e, "raw_total", None),
                    "absent": bool(getattr(e, "absent", False)) if e else False,
                    "excused": bool(getattr(e, "excused", False)) if e else False,
                }
            )
        return rows

    def _ensure_labels(self, rows: list[dict]) -> list[dict]:
        if not rows:
            return rows

        ids = [r.get("student_id") for r in rows if r.get("student_id")]
        labels = {}
        if ids:
            for s in Student.objects.filter(id__in=ids):
                labels[s.id] = _student_display_name(s)

        for r in rows:
            sid = r.get("student_id")
            if not r.get("student_label"):
                r["student_label"] = labels.get(sid, f"Student #{sid or ''}")
        return rows

    def _build_initial(self, *, window, sclass, subject) -> list[dict]:
        try:
            rows = build_mark_entry_initial(
                window=window,
                student_class=sclass,
                subject=subject,
            )
            return self._ensure_labels(rows)
        except TypeError:
            for name in ("sclass", "klass", "cls"):
                try:
                    rows = build_mark_entry_initial(window=window, **{name: sclass}, subject=subject)
                    return self._ensure_labels(rows)
                except Exception:
                    continue
        except Exception:
            pass

        return self._ensure_labels(
            self._fallback_mark_entry_initial(window=window, sclass=sclass, subject=subject)
        )

    def _parse_subject_ids(self, request):
        raw = request.GET.get("subjects") or request.POST.get("subjects") or ""
        ids: List[int] = []
        for tok in (raw.split(",") if isinstance(raw, str) else raw):
            tok = str(tok).strip()
            if tok.isdigit():
                val = int(tok)
                if val not in ids:
                    ids.append(val)
        return ids

    def _subject_nav(self, *, window, sclass, current_subject_id, seq_ids):
        allowed_ids = list(subjects_for_class(sclass, window=window).values_list("id", flat=True))
        if allowed_ids:
            seq_ids = [sid for sid in seq_ids if sid in allowed_ids]

        if current_subject_id not in seq_ids:
            seq_ids = [current_subject_id] + [i for i in seq_ids if i != current_subject_id]

        subjects_map = {s.id: s for s in Subject.objects.filter(id__in=seq_ids)}

        if not user_is_academic_master(self.request.user):
            ta_qs = ta_qs_for_user_window(self.request.user, window).filter(student_class=sclass)
            allowed_teacher_ids = set(ta_qs.values_list("subject_id", flat=True))
            seq_ids = [sid for sid in seq_ids if sid in allowed_teacher_ids or sid == current_subject_id]
            subjects_map = {s.id: s for s in Subject.objects.filter(id__in=seq_ids)}

        nav = []
        prev_url = ""
        next_url = ""

        for i, sid in enumerate(seq_ids):
            s = subjects_map.get(sid)
            if not s:
                continue

            url = reverse(
                "academic:entry-grid",
                kwargs={
                    "window_id": window.id,
                    "class_id": sclass.id,
                    "subject_id": sid,
                },
            )
            url = f"{url}?subjects={','.join(map(str, seq_ids))}"

            nav.append(
                {
                    "id": sid,
                    "name": s.name,
                    "url": url,
                    "active": sid == current_subject_id,
                }
            )

            if sid == current_subject_id:
                if i > 0:
                    prev_url = reverse(
                        "academic:entry-grid",
                        kwargs={
                            "window_id": window.id,
                            "class_id": sclass.id,
                            "subject_id": seq_ids[i - 1],
                        },
                    )
                    prev_url = f"{prev_url}?subjects={','.join(map(str, seq_ids))}"

                if i < len(seq_ids) - 1:
                    next_url = reverse(
                        "academic:entry-grid",
                        kwargs={
                            "window_id": window.id,
                            "class_id": sclass.id,
                            "subject_id": seq_ids[i + 1],
                        },
                    )
                    next_url = f"{next_url}?subjects={','.join(map(str, seq_ids))}"

        return nav, prev_url, next_url, ",".join(map(str, seq_ids)), len(seq_ids)

    def _row_meta(
        self,
        *,
        window: ExamWindow,
        sclass: StudentClass,
        subject: Subject,
        student_ids: list[int],
    ):
        existing = MarkEntry.objects.filter(
            window=window,
            subject=subject,
            student_id__in=student_ids,
        ).only("id", "student_id", "status")

        return {
            e.student_id: {
                "entry_id": e.id,
                "status": (str(e.status) or "draft"),
                "approved": (e.status == EntryStatus.APPROVED),
            }
            for e in existing
        }

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)

        window = get_object_or_404(ExamWindow, pk=kwargs["window_id"])
        sclass = get_object_or_404(StudentClass, pk=kwargs["class_id"])
        subject = get_object_or_404(Subject, pk=kwargs["subject_id"])

        if not self._check_permission(self.request.user, window, sclass, subject):
            messages.error(self.request, "You are not assigned to enter marks for this class/subject.")
            raise Http404("Not allowed.")

        if not user_is_academic_master(self.request.user):
            if _window_status_value(getattr(window, "status", "")) != _window_status_value(WindowStatus.OPEN):
                messages.error(self.request, "This window is not open for entry.")
                raise Http404("Window closed for entry.")

        seq_ids = self._parse_subject_ids(self.request)
        subject_nav, prev_url, next_url, subjects_param, selected_count = self._subject_nav(
            window=window,
            sclass=sclass,
            current_subject_id=subject.id,
            seq_ids=seq_ids,
        )

        initial_rows = self._build_initial(window=window, sclass=sclass, subject=subject)
        formset = MarkEntryFormSet(prefix="rows", initial=initial_rows)

        row_meta = self._row_meta(
            window=window,
            sclass=sclass,
            subject=subject,
            student_ids=[r["student_id"] for r in initial_rows],
        )

        ctx.update(
            window=window,
            student_class=sclass,
            subject=subject,
            formset=formset,
            subject_nav=subject_nav,
            prev_url=prev_url,
            next_url=next_url,
            subjects_param=subjects_param,
            selected_count=selected_count,
            can_submit=True,
            row_meta_json=json.dumps(row_meta),
            is_master=user_is_academic_master(self.request.user),
        )
        return ctx

    def post(self, request, window_id, class_id, subject_id):
        window = get_object_or_404(ExamWindow, pk=window_id)
        sclass = get_object_or_404(StudentClass, pk=class_id)
        subject = get_object_or_404(Subject, pk=subject_id)

        if not self._check_permission(request.user, window, sclass, subject):
            messages.error(request, "You are not assigned to enter marks for this class/subject.")
            return redirect("academic:entry-select")

        if not user_is_academic_master(request.user):
            if _window_status_value(getattr(window, "status", "")) != _window_status_value(WindowStatus.OPEN):
                messages.error(request, "This window is not open for entry.")
                return redirect("academic:entry-select")

        seq_ids = self._parse_subject_ids(request)
        subject_nav, prev_url, next_url, subjects_param, selected_count = self._subject_nav(
            window=window,
            sclass=sclass,
            current_subject_id=subject.id,
            seq_ids=seq_ids,
        )

        base_initial = self._build_initial(window=window, sclass=sclass, subject=subject)
        formset = MarkEntryFormSet(request.POST, prefix="rows", initial=base_initial)

        if not formset.is_valid():
            messages.error(request, "Please correct the errors below.")
            row_meta = self._row_meta(
                window=window,
                sclass=sclass,
                subject=subject,
                student_ids=[r["student_id"] for r in base_initial],
            )
            return render(
                request,
                self.template_name,
                {
                    "window": window,
                    "student_class": sclass,
                    "subject": subject,
                    "formset": formset,
                    "subject_nav": subject_nav,
                    "prev_url": prev_url,
                    "next_url": next_url,
                    "subjects_param": subjects_param,
                    "selected_count": selected_count,
                    "row_meta_json": json.dumps(row_meta),
                    "is_master": user_is_academic_master(request.user),
                },
            )

        formset.save(window=window, subject=subject, user=request.user)

        action = request.POST.get("action") or (
            "submit" if "submit" in request.POST or "submit_next" in request.POST else "save"
        )

        if action in {"submit", "submit_next"}:
            try:
                target_students = result_students_for_marks_grid(window, sclass, subject)
            except Exception:
                target_students = _active_students_for_class(sclass)

            qs = MarkEntry.objects.filter(
                window=window,
                subject=subject,
                student__in=target_students,
            ).exclude(status__in=[EntryStatus.APPROVED, EntryStatus.REJECTED])

            if not user_is_academic_master(request.user) and has_field(MarkEntry, "teacher"):
                qs = qs.filter(teacher=request.user)

            with transaction.atomic():
                qs.update(status=EntryStatus.SUBMITTED)

            messages.success(request, "Marks submitted for moderation.")
            log_activity(
                request.user,
                "submit",
                f"Submitted marks · {subject.name} · {sclass.name}",
                meta=f"Window: {window.name}",
            )
        else:
            messages.success(request, "Draft saved.")
            log_activity(
                request.user,
                "draft",
                f"Saved draft · {subject.name} · {sclass.name}",
                meta=f"Window: {window.name}",
            )

        if action in {"submit", "submit_next", "save_next"} and next_url:
            return redirect(next_url)

        here = reverse(
            "academic:entry-grid",
            kwargs={
                "window_id": window.id,
                "class_id": sclass.id,
                "subject_id": subject.id,
            },
        )
        if subjects_param:
            here += f"?subjects={subjects_param}"
        return redirect(here)


class AcademicSubjectsForClassView(LoginRequiredMixin, View):
    def get(self, request):
        try:
            class_id = int(request.GET.get("class_id", "0"))
            window_id = int(request.GET.get("window_id", "0"))
        except ValueError:
            return JsonResponse({"results": []})

        sclass = StudentClass.objects.filter(pk=class_id).first()
        window = ExamWindow.objects.filter(pk=window_id).first()

        if not sclass:
            return JsonResponse({"results": []})

        qs = subjects_for_class(sclass, window=window)

        if not user_is_academic_master(request.user):
            ta_qs = ta_qs_for_user_window(request.user, window).filter(student_class=sclass)
            qs = qs.filter(pk__in=ta_qs.values_list("subject_id", flat=True))

        data = [{"id": s.id, "name": s.name} for s in qs.order_by("name")]
        return JsonResponse({"results": data})


class AcademicCrossWindowSchemeListView(AcademicMasterRequiredMixin, ListView):
    model = CrossWindowScheme
    template_name = "academic/xscheme_list.html"
    context_object_name = "schemes"
    paginate_by = 25

    def get_queryset(self):
        q = (self.request.GET.get("q") or "").strip()
        qs = (
            CrossWindowScheme.objects.select_related("target_exam_type", "student_class")
            .annotate(
                components_n=Count("components", distinct=True),
                total_weight=Coalesce(
                    Sum("components__weight_pct", output_field=DEC2),
                    Value(D("0"), output_field=DEC2),
                    output_field=DEC2,
                ),
            )
            .order_by("target_exam_type__name", "student_class__name", "name")
        )
        if q:
            qs = qs.filter(
                Q(name__icontains=q)
                | Q(target_exam_type__name__icontains=q)
                | Q(student_class__name__icontains=q)
            )
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["q"] = self.request.GET.get("q", "")
        return ctx


class AcademicCrossWindowSchemeCreateView(AcademicMasterRequiredMixin, View):
    template_name = "academic/xscheme_form.html"

    def get(self, request):
        return render(
            request,
            self.template_name,
            {
                "form": CrossWindowSchemeForm(),
                "formset": CrossWindowComponentFormSet(),
                "mode": "create",
            },
        )

    def post(self, request):
        form = CrossWindowSchemeForm(request.POST)
        formset = CrossWindowComponentFormSet(request.POST)

        if form.is_valid() and formset.is_valid():
            total = sum(
                D(str(cd["weight_pct"]))
                for cd in formset.cleaned_data
                if cd and not cd.get("DELETE")
            )
            if (total - D("100")).copy_abs() > D("0.01"):
                messages.error(request, f"Component weights must sum to 100. Current total: {total}.")
                return render(
                    request,
                    self.template_name,
                    {"form": form, "formset": formset, "mode": "create"},
                )

            with transaction.atomic():
                scheme = form.save()
                formset.instance = scheme
                formset.save()

            messages.success(request, "Cross-window scheme saved.")
            log_activity(
                request.user,
                "draft",
                f"Created scheme • {scheme.name}",
                meta=f"Target: {scheme.target_exam_type} • Class: {scheme.student_class or 'All'}",
            )
            try:
                notify_scheme_change(scheme, action="created")
            except Exception:
                pass
            return redirect("academic:combine-list")

        return render(
            request,
            self.template_name,
            {"form": form, "formset": formset, "mode": "create"},
        )


class AcademicCrossWindowSchemeUpdateView(AcademicMasterRequiredMixin, View):
    template_name = "academic/xscheme_form.html"

    def get_object(self, pk):
        return get_object_or_404(CrossWindowScheme, pk=pk)

    def get(self, request, pk):
        scheme = self.get_object(pk)
        return render(
            request,
            self.template_name,
            {
                "form": CrossWindowSchemeForm(instance=scheme),
                "formset": CrossWindowComponentFormSet(instance=scheme),
                "scheme": scheme,
                "mode": "edit",
            },
        )

    def post(self, request, pk):
        scheme = self.get_object(pk)
        form = CrossWindowSchemeForm(request.POST, instance=scheme)
        formset = CrossWindowComponentFormSet(request.POST, instance=scheme)

        if form.is_valid() and formset.is_valid():
            total = sum(
                D(str(cd["weight_pct"]))
                for cd in formset.cleaned_data
                if cd and not cd.get("DELETE")
            )
            if (total - D("100")).copy_abs() > D("0.01"):
                messages.error(request, f"Component weights must sum to 100. Current total: {total}.")
                return render(
                    request,
                    self.template_name,
                    {
                        "form": form,
                        "formset": formset,
                        "scheme": scheme,
                        "mode": "edit",
                    },
                )

            with transaction.atomic():
                scheme = form.save()
                formset.instance = scheme
                formset.save()

            messages.success(request, "Cross-window scheme updated.")
            log_activity(
                request.user,
                "draft",
                f"Updated scheme • {scheme.name}",
                meta=f"Target: {scheme.target_exam_type} • Class: {scheme.student_class or 'All'}",
            )
            try:
                notify_scheme_change(scheme, action="updated")
            except Exception:
                pass
            return redirect("academic:combine-list")

        return render(
            request,
            self.template_name,
            {"form": form, "formset": formset, "scheme": scheme, "mode": "edit"},
        )


class AcademicCrossWindowSchemeDeleteView(AcademicMasterRequiredMixin, DeleteView):
    model = CrossWindowScheme
    template_name = "academic/confirm_delete.html"
    success_url = reverse_lazy("academic:combine-list")

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        name = self.object.name
        try:
            notify_scheme_change(self.object, action="deleted")
        except Exception:
            pass
        self.object.delete()
        messages.success(request, f"Deleted cross-window scheme • {name}.")
        return redirect(self.success_url)


# ─────────────────────────────────────────────────────────────
# CLASS TEACHER ASSIGNMENTS (Academic)
# ─────────────────────────────────────────────────────────────
class AcademicClassTeacherAssignmentListView(AcademicMasterRequiredMixin, ListView):
    model = ClassTeacherAssignment
    template_name = "academic/class_teacher/assignment_list.html"
    context_object_name = "assignments"
    paginate_by = 40

    def get_queryset(self):
        qs = ClassTeacherAssignment.objects.select_related("staff", "student_class")

        if CT_ASSIGN_SESSION_FIELD:
            qs = qs.select_related(CT_ASSIGN_SESSION_FIELD)
        if CT_ASSIGN_TERM_FIELD:
            qs = qs.select_related(CT_ASSIGN_TERM_FIELD)

        current_session, current_term = _ct_current_session_term()

        q = (self.request.GET.get("q") or "").strip()
        show_all = (self.request.GET.get("all") or "").strip() == "1"

        if not show_all:
            qs = qs.filter(**_ct_assignment_filter_kwargs(current_session, current_term))

        if q:
            name_q = Q(student_class__name__icontains=q)
            if has_field(Staff, "firstname"):
                name_q |= Q(staff__firstname__icontains=q)
            if has_field(Staff, "first_name"):
                name_q |= Q(staff__first_name__icontains=q)
            if has_field(Staff, "surname"):
                name_q |= Q(staff__surname__icontains=q)
            if has_field(Staff, "last_name"):
                name_q |= Q(staff__last_name__icontains=q)
            qs = qs.filter(name_q)

        if has_field(ClassTeacherAssignment, "active"):
            active = self.request.GET.get("active")
            if active in ("true", "false"):
                qs = qs.filter(active=(active == "true"))

        order_fields = []
        if CT_ASSIGN_SESSION_FIELD:
            order_fields.append(f"{CT_ASSIGN_SESSION_FIELD}__name")
        if CT_ASSIGN_TERM_FIELD:
            order_fields.append(f"{CT_ASSIGN_TERM_FIELD}__name")
        order_fields.append("student_class__name")
        if has_field(Staff, "surname"):
            order_fields.append("staff__surname")
        elif has_field(Staff, "last_name"):
            order_fields.append("staff__last_name")
        if has_field(Staff, "firstname"):
            order_fields.append("staff__firstname")
        elif has_field(Staff, "first_name"):
            order_fields.append("staff__first_name")

        return qs.order_by(*(order_fields or ["id"]))

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        current_session, current_term = _ct_current_session_term()

        current_qs = ClassTeacherAssignment.objects.filter(
            **_ct_assignment_filter_kwargs(current_session, current_term)
        )

        ctx.update(
            title="Class Teacher Assignments",
            current_session=current_session,
            current_term=current_term,
            q=(self.request.GET.get("q") or "").strip(),
            total_assignments=current_qs.count(),
            add_url=safe_reverse("academic:class-teacher-assign-create"),
            reports_url=safe_reverse("academic:class-teacher-report-overview"),
        )
        return ctx


class AcademicClassTeacherAssignmentCreateView(AcademicMasterRequiredMixin, CreateView):
    model = ClassTeacherAssignment
    form_class = AcademicClassTeacherAssignmentForm
    template_name = "academic/class_teacher/assignment_form.html"
    success_url = reverse_lazy("academic:class-teacher-assign-list")

    def form_valid(self, form):
        messages.success(self.request, "Class teacher assignment created successfully.")
        return super().form_valid(form)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            title="Create Class Teacher Assignment",
            cancel_url=safe_reverse("academic:class-teacher-assign-list"),
        )
        return ctx


class AcademicClassTeacherAssignmentUpdateView(AcademicMasterRequiredMixin, UpdateView):
    model = ClassTeacherAssignment
    form_class = AcademicClassTeacherAssignmentForm
    template_name = "academic/class_teacher/assignment_form.html"
    success_url = reverse_lazy("academic:class-teacher-assign-list")

    def form_valid(self, form):
        messages.success(self.request, "Class teacher assignment updated successfully.")
        return super().form_valid(form)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            title="Edit Class Teacher Assignment",
            cancel_url=safe_reverse("academic:class-teacher-assign-list"),
        )
        return ctx


class AcademicClassTeacherAssignmentDeleteView(AcademicMasterRequiredMixin, DeleteView):
    model = ClassTeacherAssignment
    template_name = "academic/confirm_delete.html"
    success_url = reverse_lazy("academic:class-teacher-assign-list")

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        class_name = str(self.object.student_class)
        self.object.delete()
        messages.success(request, f"Deleted class teacher assignment for {class_name}.")
        return redirect(self.success_url)


# ─────────────────────────────────────────────────────────────
# CLASS TEACHER REPORTS (Academic view)
# ─────────────────────────────────────────────────────────────
class AcademicClassTeacherReportOverviewView(AcademicMasterRequiredMixin, TemplateView):
    template_name = "academic/class_teacher/report_overview.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)

        if StudentClosingReport is None:
            ctx["reports_available"] = False
            return ctx

        current_session, current_term = _ct_current_session_term()

        assignments_qs = ClassTeacherAssignment.objects.filter(
            **_ct_assignment_filter_kwargs(current_session, current_term)
        ).select_related("staff", "student_class")

        assignment_map = {a.student_class_id: a for a in assignments_qs}

        reports_qs = StudentClosingReport.objects.filter(
            **_ct_report_filter_kwargs(current_session, current_term)
        ).select_related(*_ct_report_select_related_fields())

        report_count_map = defaultdict(int)
        complete_count_map = defaultdict(int)
        submitted_count_map = defaultdict(int)

        for report in reports_qs:
            cid = getattr(report, "student_class_id", None)
            if not cid:
                continue
            report_count_map[cid] += 1
            if _ct_report_is_complete(report):
                complete_count_map[cid] += 1
            if str(getattr(report, "status", "")).lower() == "submitted":
                submitted_count_map[cid] += 1

        cards = []
        classes = StudentClass.objects.all().order_by("name")
        for klass in classes:
            students_count = _ct_students_for_class(
                klass,
                session=current_session,
                term=current_term,
            ).count()

            assignment = assignment_map.get(klass.id)

            cards.append(
                {
                    "student_class": klass,
                    "assignment": assignment,
                    "assigned_teacher_name": _ct_staff_name(
                        getattr(assignment, "staff", None)
                    ) if assignment else "Not assigned",
                    "students_count": students_count,
                    "reports_count": report_count_map.get(klass.id, 0),
                    "complete_count": complete_count_map.get(klass.id, 0),
                    "submitted_count": submitted_count_map.get(klass.id, 0),
                    "pending_count": max(students_count - complete_count_map.get(klass.id, 0), 0),
                    "detail_url": safe_reverse(
                        "academic:class-teacher-report-class",
                        class_id=klass.id,
                    ),
                }
            )

        ctx.update(
            reports_available=True,
            current_session=current_session,
            current_term=current_term,
            cards=cards,
            assignment_list_url=safe_reverse("academic:class-teacher-assign-list"),
            assignment_create_url=safe_reverse("academic:class-teacher-assign-create"),
        )
        return ctx


class AcademicClassTeacherReportClassView(AcademicMasterRequiredMixin, TemplateView):
    template_name = "academic/class_teacher/report_class.html"

    def dispatch(self, request, *args, **kwargs):
        self.current_session, self.current_term = _ct_current_session_term()
        self.student_class = get_object_or_404(StudentClass, pk=kwargs["class_id"])
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)

        if StudentClosingReport is None:
            ctx["reports_available"] = False
            return ctx

        students = list(
            _ct_students_for_class(
                self.student_class,
                session=self.current_session,
                term=self.current_term,
            )
        )

        report_qs = StudentClosingReport.objects.filter(
            student_id__in=[s.id for s in students],
            **_ct_report_filter_kwargs(self.current_session, self.current_term),
        ).select_related(*_ct_report_select_related_fields())

        report_map = {r.student_id: r for r in report_qs}

        exam_window = None
        try:
            if callable(teacher_current_report_window):
                exam_window = teacher_current_report_window(
                    session=self.current_session,
                    term=self.current_term,
                    student_class=self.student_class,
                )
        except Exception:
            exam_window = None

        rows = []
        for student in students:
            report = report_map.get(student.id)

            snapshot = {}
            try:
                if callable(teacher_student_result_snapshot):
                    snapshot = teacher_student_result_snapshot(
                        student,
                        session=self.current_session,
                        term=self.current_term,
                        window=exam_window,
                    ) or {}
            except Exception:
                snapshot = {}

            rows.append(
                {
                    "student": student,
                    "student_name": _ct_student_name(student),
                    "registration_number": getattr(student, "registration_number", "") or "—",
                    "report": report,
                    "report_status": getattr(report, "status", "missing") if report else "missing",
                    "is_complete": _ct_report_is_complete(report),
                    "result_average": _ct_snapshot_get(snapshot, "average"),
                    "result_letter": _ct_snapshot_get(snapshot, "letter", ""),
                    "position": _ct_snapshot_get(snapshot, "position"),
                    "updated_at": getattr(report, "updated_at", None) if report else None,
                    "class_teacher_name": _ct_staff_name(
                        getattr(report, "class_teacher", None)
                        or getattr(getattr(report, "class_teacher_assignment", None), "staff", None)
                    ) if report else "—",
                    "detail_url": safe_reverse(
                        "academic:class-teacher-report-detail",
                        class_id=self.student_class.id,
                        student_id=student.id,
                    ),
                }
            )

        ctx.update(
            reports_available=True,
            student_class=self.student_class,
            current_session=self.current_session,
            current_term=self.current_term,
            rows=rows,
            total_students=len(rows),
            complete_count=sum(1 for r in rows if r["is_complete"]),
            submitted_count=sum(1 for r in rows if str(r["report_status"]).lower() == "submitted"),
            back_url=safe_reverse("academic:class-teacher-report-overview"),
        )
        return ctx


class AcademicClassTeacherReportDetailView(AcademicMasterRequiredMixin, TemplateView):
    template_name = "academic/class_teacher/report_detail.html"

    def dispatch(self, request, *args, **kwargs):
        self.current_session, self.current_term = _ct_current_session_term()
        self.student_class = get_object_or_404(StudentClass, pk=kwargs["class_id"])
        self.student = get_object_or_404(Student, pk=kwargs["student_id"])
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)

        if StudentClosingReport is None:
            ctx["reports_available"] = False
            return ctx

        report = (
            StudentClosingReport.objects.filter(
                student=self.student,
                **_ct_report_filter_kwargs(self.current_session, self.current_term),
            )
            .select_related(*_ct_report_select_related_fields())
            .first()
        )

        exam_window = None
        try:
            if callable(teacher_current_report_window):
                exam_window = teacher_current_report_window(
                    session=self.current_session,
                    term=self.current_term,
                    student_class=self.student_class,
                )
        except Exception:
            exam_window = None

        snapshot = {}
        try:
            if callable(teacher_student_result_snapshot):
                snapshot = teacher_student_result_snapshot(
                    self.student,
                    session=self.current_session,
                    term=self.current_term,
                    window=exam_window,
                ) or {}
        except Exception:
            snapshot = {}

        subject_rows = _ct_snapshot_get(snapshot, "subjects", []) or []

        ctx.update(
            reports_available=True,
            student=self.student,
            student_name=_ct_student_name(self.student),
            student_class=self.student_class,
            current_session=self.current_session,
            current_term=self.current_term,
            report=report,
            snapshot=snapshot,
            subject_rows=subject_rows,
            is_complete=_ct_report_is_complete(report),
            class_teacher_name=_ct_staff_name(
                getattr(report, "class_teacher", None)
                or getattr(getattr(report, "class_teacher_assignment", None), "staff", None)
            ) if report else "—",
            back_url=safe_reverse(
                "academic:class-teacher-report-class",
                class_id=self.student_class.id,
            ),
        )
        return ctx
