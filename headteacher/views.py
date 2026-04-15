"""
headteacher/views.py — November 2025
Complete Head-Teacher views with robust URL reversing.

Includes:
• Dashboard
• Students: list/detail/create/update/delete, bulk assign to term, historical assignments
• Staff:    list/detail/create/update/delete
• SMS:      send, history (paginated), credit balance, bulk delete
• Events:   list/detail/create/update/delete   (only if 'event' app is installed)
• Accounts: quick creators for Parent and Teacher users
"""
from __future__ import annotations

import calendar
import datetime as dt
import json
import logging
from calendar import month_name
from typing import Dict, List

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.db.models import Count
from django.http import (
    HttpResponse,
    HttpResponseRedirect,
    JsonResponse,
)
from django.shortcuts import redirect, render
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.utils.timezone import now
from django.views import View
from django.views.generic import (
    CreateView,
    DeleteView,
    DetailView,
    ListView,
    TemplateView,
    UpdateView,
)

# ─── Domain models & forms ────────────────────────────────────────────────────
from apps.corecode.models import AcademicSession, AcademicTerm, StudentClass
from apps.finance.models import Invoice
from apps.staffs.forms import StaffForm
from apps.staffs.models import Staff
from apps.students.forms import StudentForm
from apps.students.models import Student, StudentTermAssignment
from accounts.forms import ParentUserCreationForm, TeacherUserCreationForm
from sms.beem_service import check_balance, send_sms
from sms.models import SentSMS

# The Event app is optional
try:
    from event.forms import EventForm
    from event.models import Event
except ModuleNotFoundError:
    Event, EventForm = None, None  # Fallback when the app isn't installed

logger = logging.getLogger(__name__)
THIS_YEAR = now().year
MONTH_LABELS = [month_name[m][:3] for m in range(1, 13)]


# ==============================================================================
# Helpers
# ==============================================================================
_NS = "headteacher"

def _url(name: str, fallback: str = "/") -> str:
    """
    Robust reverse: try 'headteacher:<name>', then '<name>', then literal fallback.
    """
    try:
        return reverse(f"{_NS}:{name}")
    except NoReverseMatch:
        try:
            return reverse(name)
        except NoReverseMatch:
            return fallback


class HeadTeacherRequiredMixin(LoginRequiredMixin):
    """
    Grants access if the user:
      • has a HeadTeacherUser profile, OR
      • is a Django superuser, OR
      • belongs to the 'Head-Teacher' group
    """
    def dispatch(self, request, *args, **kwargs):
        user = request.user
        ok = (
            getattr(user, "headteacheruser", None) is not None
            or user.is_superuser
            or user.groups.filter(name="Head-Teacher").exists()
        )
        if not ok:
            raise PermissionDenied("Only Head-Teachers may access this page.")
        return super().dispatch(request, *args, **kwargs)


# ==============================================================================
# Dashboard
# ==============================================================================
class DashboardView(HeadTeacherRequiredMixin, TemplateView):
    template_name = "headteacher/dashboard.html"

    # ---------- internal helpers ----------
    def _school_name(self) -> str:
        return getattr(settings, "SCHOOL_NAME", "School Dashboard")

    def _admission_field(self) -> str | None:
        candidates = [
            "admission_date", "date_of_admission", "admitted_on",
            "enrolment_date", "enrollment_date",
            "created", "created_at", "created_on", "timestamp", "date_joined",
        ]
        fields = {f.name for f in Student._meta.get_fields()}
        for c in candidates:
            if c in fields:
                return c
        return None

    def _class_field(self) -> str | None:
        fields = {f.name for f in Student._meta.get_fields()}
        for c in ["current_class", "student_class", "klass", "class_assigned"]:
            if c in fields:
                return c
        return None

    def _last_12_month_pairs(self):
        today = timezone.localdate()
        y, m = today.year, today.month
        pairs = []
        for _ in range(12):
            pairs.append((y, m))
            m -= 1
            if m == 0:
                m = 12
                y -= 1
        return list(reversed(pairs))

    # ---------- context ----------
    def get_context_data(self, **kw):
        ctx = super().get_context_data(**kw)
        ctx["school_name"] = self._school_name()

        # KPIs
        ctx["summary_cards"] = [
            {"label": "Active Students", "count": Student.objects.filter(current_status="active", completed=False).count()},
            {"label": "Active Staff",    "count": Staff.objects.filter(current_status="active").count()},
            {"label": "Classes",         "count": StudentClass.objects.count()},
        ]

        # Admissions last 12 months
        pairs = self._last_12_month_pairs()
        ctx["months"] = json.dumps([calendar.month_abbr[m] for (_, m) in pairs])
        adm_field = self._admission_field()
        if adm_field:
            ctx["admit_vals"] = json.dumps([
                Student.objects.filter(**{f"{adm_field}__year": y, f"{adm_field}__month": m}).count()
                for (y, m) in pairs
            ])
        else:
            ctx["admit_vals"] = json.dumps([0] * 12)

        # Gender split
        male   = Student.objects.filter(gender__iexact="male").count()
        female = Student.objects.filter(gender__iexact="female").count()
        other  = (Student.objects.exclude(gender__iexact="male")
                               .exclude(gender__iexact="female")
                               .exclude(gender__isnull=True)
                               .exclude(gender="").count())
        ctx["gender_labels"] = json.dumps(["Male", "Female", "Other"])
        ctx["gender_vals"]   = json.dumps([male, female, other])

        # Students by class
        cls_field = self._class_field()
        labels, vals = [], []
        if cls_field:
            rows = (
                Student.objects.filter(current_status="active", completed=False)
                .values(f"{cls_field}__name")
                .annotate(c=Count("id"))
                .order_by(f"{cls_field}__name")
            )
            for r in rows:
                labels.append(r.get(f"{cls_field}__name") or "Unassigned")
                vals.append(r["c"])
        ctx["class_labels"] = json.dumps(labels)
        ctx["class_vals"]   = json.dumps(vals)

        # Upcoming events (if app exists)
        if Event:
            now_dt = timezone.now()
            until  = now_dt + dt.timedelta(days=30)
            sess   = AcademicSession.objects.filter(current=True).first()
            term   = AcademicTerm.objects.filter(current=True).first()
            qs = Event.objects.filter(date__gte=now_dt, date__lte=until)
            if sess and term:
                qs = qs.filter(session=sess, term=term)
            ctx["upcoming_events"] = qs.order_by("date")[:10]
        else:
            ctx["upcoming_events"] = []

        return ctx


# ==============================================================================
# Students
# ==============================================================================
class StudentMixin(HeadTeacherRequiredMixin):
    model = Student
    form_class = StudentForm

    def get_success_url(self) -> str:
        return _url("headteacher_student_list", "/headteacher/students/")

    def get_context_data(self, **kw):
        ctx = super().get_context_data(**kw)
        ctx["student_classes"] = StudentClass.objects.all()
        return ctx


class StudentListView(StudentMixin, ListView):
    template_name = "headteacher/students/student_list.html"
    context_object_name = "students"

    def get_queryset(self):
        return Student.objects.filter(completed=False)

    def get_context_data(self, **kw):
        ctx = super().get_context_data(**kw)
        qs = ctx["students"]
        ctx["total_male"]    = qs.filter(gender="male").count()
        ctx["total_female"]  = qs.filter(gender="female").count()
        ctx["overall_total"] = qs.count()

        term = AcademicTerm.objects.filter(current=True).first()
        sess = AcademicSession.objects.filter(current=True).first()
        ctx["current_term"], ctx["current_session"] = term, sess

        if term and sess:
            assigned = (StudentTermAssignment.objects
                        .filter(academic_term=term, academic_session=sess, student__in=qs)
                        .values_list("student_id", flat=True))
            ctx["student_term_assignments"] = {sid: True for sid in assigned}
        else:
            ctx["student_term_assignments"] = {}
        return ctx


class StudentDetailView(StudentMixin, DetailView):
    template_name = "headteacher/students/student_detail.html"

    def get_context_data(self, **kw):
        ctx = super().get_context_data(**kw)
        current_session = AcademicSession.objects.filter(current=True).first()
        ctx["payments"] = Invoice.objects.filter(student=self.object)
        ctx["term_assignments"] = (
            StudentTermAssignment.objects.filter(student=self.object, academic_session=current_session)
            if current_session else StudentTermAssignment.objects.none()
        )
        return ctx


class StudentCreateView(StudentMixin, CreateView):
    template_name = "headteacher/students/student_form.html"
    success_message = "Student added."

    def form_valid(self, form):
        messages.success(self.request, self.success_message)
        return super().form_valid(form)


class StudentUpdateView(StudentMixin, UpdateView):
    template_name = "headteacher/students/student_form.html"
    success_message = "Student updated."

    def form_valid(self, form):
        messages.success(self.request, self.success_message)
        return super().form_valid(form)


class StudentDeleteView(HeadTeacherRequiredMixin, DeleteView):
    model = Student
    template_name = "headteacher/students/student_confirm_delete.html"

    def get_success_url(self) -> str:
        return _url("headteacher_student_list", "/headteacher/students/")

    def get_context_data(self, **kw):
        # only the object is needed by the confirm template
        return {"object": self.get_object()}

    def post(self, request, *args, **kwargs):
        self.get_object().delete()
        messages.success(request, "Student record deleted.")
        return HttpResponseRedirect(self.get_success_url())


class AssignStudentsToTermView(HeadTeacherRequiredMixin, View):
    template_name = "headteacher/students/assign_term.html"

    def get(self, request):
        term = AcademicTerm.objects.filter(current=True).first()
        sess = AcademicSession.objects.filter(current=True).first()
        if not (term and sess):
            messages.error(request, "Set current term & session first.")
            return redirect(_url("headteacher_student_list", "/headteacher/students/"))

        assigned = (StudentTermAssignment.objects
                    .filter(academic_term=term, academic_session=sess)
                    .values_list("student_id", flat=True))

        ctx = {
            "students": (Student.objects.filter(current_status="active", completed=False)
                         .exclude(id__in=assigned)),
            "term": term,
            "session": sess,
        }
        return render(request, self.template_name, ctx)

    def post(self, request):
        ids  = request.POST.getlist("students")
        term = AcademicTerm.objects.filter(current=True).first()
        sess = AcademicSession.objects.filter(current=True).first()
        if not (term and sess):
            messages.error(request, "Set current term & session first.")
            return redirect(_url("headteacher_student_list", "/headteacher/students/"))

        for sid in ids:
            StudentTermAssignment.objects.get_or_create(
                student_id=sid,
                academic_term=term,
                academic_session=sess,
                defaults={"assigned_date": timezone.now()},
            )
        messages.success(request, f"Assigned {len(ids)} student(s).")
        return redirect(_url("headteacher_student_list", "/headteacher/students/"))


class HeadTeacherHistoricalTermAssignmentsView(HeadTeacherRequiredMixin, DetailView):
    model = Student
    template_name = "students/historical_term_assignments.html"
    context_object_name = "student"

    def get_context_data(self, **kw):
        ctx = super().get_context_data(**kw)
        session_id = self.request.GET.get("session_id")
        if session_id:
            try:
                sess = AcademicSession.objects.get(id=session_id)
                ctx["term_assignments"] = StudentTermAssignment.objects.filter(
                    student=self.object, academic_session=sess
                )
                ctx["selected_session"] = sess
            except AcademicSession.DoesNotExist:
                ctx["term_assignments"] = StudentTermAssignment.objects.none()
        else:
            ctx["term_assignments"] = StudentTermAssignment.objects.filter(student=self.object)
        ctx["academic_sessions"] = AcademicSession.objects.all().order_by("-name")
        return ctx


# ==============================================================================
# Staff
# ==============================================================================
class StaffMixin(HeadTeacherRequiredMixin):
    model = Staff
    form_class = StaffForm

    def get_success_url(self) -> str:
        return _url("headteacher_staff_list", "/headteacher/staff/")

    def get_context_data(self, **kw):
        ctx = super().get_context_data(**kw)
        ctx["categories"]  = Staff.STAFF_CATEGORIES
        ctx["departments"] = Staff.DEPARTMENT_CHOICES
        return ctx


class StaffListView(StaffMixin, ListView):
    template_name = "headteacher/staffs/staff_list.html"
    context_object_name = "staff_list"

    def get_queryset(self):
        return Staff.objects.filter(current_status="active")


class StaffDetailView(StaffMixin, DetailView):
    template_name = "headteacher/staffs/staff_detail.html"
    context_object_name = "staff"

    def get_context_data(self, **kw):
        staff = self.object
        ctx = super().get_context_data(**kw)
        ctx["bank_details"] = {
            "bank_name":      staff.bank_name,
            "account_number": staff.bank_account_number,
            "branch":         staff.bank_branch,
        }
        ctx["emergency_contact"] = {
            "name":   staff.emergency_contact_name,
            "number": staff.emergency_contact_number,
        }
        if staff.has_helsb:
            pct = staff.helsb_rate
            amt = staff.salary * staff.helsb_rate_as_decimal
            ctx["helsb_display"] = f"{pct:.0f}% ( {amt:,.0f} TZS )"
        else:
            ctx["helsb_display"] = "None"
        return ctx


class StaffCreateView(StaffMixin, CreateView):
    template_name = "headteacher/staffs/staff_form.html"
    success_message = "Staff member added."

    def form_valid(self, form):
        messages.success(self.request, self.success_message)
        return super().form_valid(form)


class StaffUpdateView(StaffMixin, UpdateView):
    template_name = "headteacher/staffs/staff_form.html"
    success_message = "Staff member updated."

    def form_valid(self, form):
        messages.success(self.request, self.success_message)
        return super().form_valid(form)


class StaffDeleteView(HeadTeacherRequiredMixin, DeleteView):
    model = Staff
    template_name = "headteacher/staffs/staff_confirm_delete.html"

    def get_success_url(self) -> str:
        return _url("headteacher_staff_list", "/headteacher/staff/")

    def get_context_data(self, **kw):
        return {"object": self.get_object()}

    def post(self, request, *args, **kwargs):
        self.get_object().delete()
        messages.success(request, "Staff record deleted.")
        return HttpResponseRedirect(self.get_success_url())


# ==============================================================================
# SMS
# ==============================================================================
class SendSMSView(HeadTeacherRequiredMixin, View):
    template_name = "headteacher/sms/send_sms.html"

    def get(self, request):
        ctx = {
            "students": Student.objects.filter(current_status="active", completed=False),
            "staff":    Staff.objects.filter(current_status="active"),
            "classes":  StudentClass.objects.all(),
        }
        return render(request, self.template_name, ctx)

    def post(self, request):
        msg = (request.POST.get("message") or "").strip()
        rtype = request.POST.get("recipient_type")
        class_id = request.POST.get("class_id")
        recps: List[Dict] = []

        # Normalise to +255#########
        def _tz(num: str) -> str:
            if num.startswith("+255"):
                return num
            digits = "".join(filter(str.isdigit, num))[-9:]
            return "+255" + digits if digits else ""

        if rtype == "students":
            students = (
                Student.objects.filter(current_status="active", completed=False, current_class_id=class_id)
                if class_id else
                Student.objects.filter(id__in=request.POST.getlist("student_ids"))
            )
            for stu in students:
                for num in (stu.guardian1_mobile_number, stu.guardian2_mobile_number):
                    num = _tz(num or "")
                    if num:
                        recps.append({
                            "dest_addr": num,
                            "first_name": stu.firstname,
                            "last_name":  stu.surname,
                        })
        elif rtype == "staff":
            for st in Staff.objects.filter(id__in=request.POST.getlist("staff_ids"), current_status="active"):
                num = _tz(st.mobile_number or "")
                if num:
                    recps.append({
                        "dest_addr": num,
                        "first_name": st.firstname,
                        "last_name":  st.surname,
                    })

        if not msg:
            messages.error(request, "Message body is empty.")
            return redirect(_url("headteacher_sms_send", "/headteacher/sms/send/"))
        if not recps:
            messages.error(request, "No valid recipients.")
            return redirect(_url("headteacher_sms_send", "/headteacher/sms/send/"))

        # Deduplicate by phone
        recps = list({r["dest_addr"]: r for r in recps}.values())

        try:
            resp = send_sms(msg, recps)
            if resp.get("successful"):
                messages.success(request, f"SMS sent to {len(recps)} recipient(s).")
            else:
                messages.error(request, resp.get("error", "Unknown error"))
        except Exception as exc:
            messages.error(request, f"Unexpected error: {exc}")

        return redirect(_url("headteacher_sms_send", "/headteacher/sms/send/"))


class SMSHistoryView(HeadTeacherRequiredMixin, ListView):
    template_name = "headteacher/sms/sms_history.html"
    context_object_name = "messages"
    paginate_by = 50

    def get_queryset(self):
        return SentSMS.objects.order_by("-sent_date")


class SMSBalanceView(HeadTeacherRequiredMixin, TemplateView):
    template_name = "headteacher/sms/balance.html"

    def get_context_data(self, **kw):
        ctx = super().get_context_data(**kw)
        resp = check_balance()
        ctx["error"] = resp.get("error")
        ctx["balance"] = resp.get("data", {}).get("credit_balance", "N/A")
        return ctx


class SMSBulkDeleteView(HeadTeacherRequiredMixin, View):
    """
    Deletes multiple SentSMS rows. Expects POST with 'sms_ids' list.
    Returns 204 on success (the history page can fetch() and refresh).
    """
    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        ids = request.POST.getlist("sms_ids")
        if not ids:
            return JsonResponse({"error": "No IDs supplied."}, status=400)
        deleted, _ = SentSMS.objects.filter(id__in=ids).delete()
        messages.success(request, f"Deleted {deleted} message(s).")
        return HttpResponse(status=204)


# ==============================================================================
# Events (only if the event app is installed)
# ==============================================================================
if Event and EventForm:
    class EventMixin(HeadTeacherRequiredMixin):
        model = Event
        form_class = EventForm

        def get_success_url(self) -> str:
            return _url("headteacher_event_list", "/headteacher/events/")

        def _current(self):
            sess = AcademicSession.objects.filter(current=True).first()
            term = AcademicTerm.objects.filter(current=True).first()
            return sess, term

    class EventListView(EventMixin, ListView):
        template_name = "headteacher/events/event_list.html"
        context_object_name = "events"

        def get_queryset(self):
            sess, term = self._current()
            qs = Event.objects.all()
            if sess and term:
                qs = qs.filter(session=sess, term=term)
            return qs.order_by("-created_at")

        def get_context_data(self, **kw):
            ctx = super().get_context_data(**kw)

            def human_age(d):
                delta = timezone.now() - d
                s = int(abs(delta.total_seconds()))
                if s < 60:  return f"{s} seconds"
                m = s // 60
                if m < 60:  return f"{m} minutes"
                h = m // 60
                if h < 24:  return f"{h} hours"
                d = h // 24
                if d < 365: return f"{d} days"
                return "Over a year ago"

            for e in ctx["events"]:
                e.time_since_creation = human_age(e.created_at)

            ctx["current_session"], ctx["current_term"] = self._current()
            return ctx

    class EventDetailView(EventMixin, DetailView):
        template_name = "headteacher/events/event_detail.html"
        context_object_name = "event"

    class EventCreateView(EventMixin, CreateView):
        template_name = "headteacher/events/event_form.html"
        success_message = "Event created."

        def form_valid(self, form):
            sess, term = self._current()
            if not (sess and term):
                messages.error(self.request, "Set current session & term first.")
                return redirect(_url("headteacher_event_list", "/headteacher/events/"))
            form.instance.session = sess
            form.instance.term = term
            messages.success(self.request, self.success_message)
            return super().form_valid(form)

    class EventUpdateView(EventMixin, UpdateView):
        template_name = "headteacher/events/event_form.html"
        success_message = "Event updated."

        def form_valid(self, form):
            messages.success(self.request, self.success_message)
            return super().form_valid(form)

    class EventDeleteView(HeadTeacherRequiredMixin, DeleteView):
        model = Event
        template_name = "headteacher/events/event_delete.html"

        def get_success_url(self) -> str:
            return _url("headteacher_event_list", "/headteacher/events/")

        def get_context_data(self, **kw):
            return {"object": self.get_object()}

        def post(self, request, *args, **kwargs):
            self.get_object().delete()
            messages.success(request, "Event deleted.")
            return HttpResponseRedirect(self.get_success_url())


# ==============================================================================
# Quick account creators (Parents / Teachers)
# ==============================================================================
class CreateParentUserView(HeadTeacherRequiredMixin, View):
    template_name = "headteacher/accounts/create_parent.html"
    form_class = ParentUserCreationForm

    def get(self, request):
        return render(request, self.template_name, {"form": self.form_class()})

    def post(self, request):
        form = self.form_class(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, "Parent account created.")
            return redirect(_url("headteacher_dashboard", "/headteacher/"))
        return render(request, self.template_name, {"form": form})


class CreateTeacherUserView(HeadTeacherRequiredMixin, View):
    template_name = "headteacher/accounts/create_teacher.html"
    form_class = TeacherUserCreationForm

    def get(self, request):
        return render(request, self.template_name, {"form": self.form_class()})

    def post(self, request):
        form = self.form_class(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, "Teacher account created.")
            return redirect(_url("headteacher_dashboard", "/headteacher/"))
        return render(request, self.template_name, {"form": form})
