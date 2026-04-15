from __future__ import annotations

import calendar
import datetime as dt
import json

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.db.models import Count, Q
from django.db.models.functions import TruncMonth
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views import View
from django.views.generic import DetailView, ListView, TemplateView

from apps.corecode.models import AcademicSession, AcademicTerm, StudentClass
from apps.students.models import Student, StudentTermAssignment
from sms.beem_service import check_balance, send_sms
from sms.models import SentSMS

try:
    from apps.finance.models import Invoice, StudentAccount
except Exception:  # pragma: no cover
    Invoice = None
    StudentAccount = None

try:
    from apps.staffs.models import Staff
except Exception:  # pragma: no cover
    Staff = None


# =========================================================
# Helpers
# =========================================================
def _current_term():
    return AcademicTerm.objects.filter(current=True).first()


def _current_session():
    return AcademicSession.objects.filter(current=True).first()


def _month_start(value: dt.date) -> dt.date:
    return value.replace(day=1)


def _shift_month(value: dt.date, delta: int) -> dt.date:
    month_index = (value.year * 12 + value.month - 1) + delta
    year = month_index // 12
    month = (month_index % 12) + 1
    return dt.date(year, month, 1)


def _normalize_tz_phone(number: str) -> str:
    """
    Normalize to +255XXXXXXXXX where possible.
    Keeps last 9 digits and prefixes +255.
    """
    if not number:
        return ""

    raw = str(number).strip()
    if raw.startswith("+255"):
        digits = "".join(ch for ch in raw if ch.isdigit())
        return f"+{digits}" if len(digits) == 12 else ""

    digits = "".join(ch for ch in raw if ch.isdigit())
    if digits.startswith("255") and len(digits) >= 12:
        return f"+{digits[:12]}"

    last9 = digits[-9:]
    return f"+255{last9}" if len(last9) == 9 else ""


def _is_bursor_user(user) -> bool:
    if not user.is_authenticated:
        return False

    return (
        getattr(user, "bursoruser", None) is not None
        or user.is_superuser
        or user.groups.filter(name__in=["Bursor", "Bursar"]).exists()
    )


def _student_base_queryset():
    return (
        Student.objects
        .filter(completed=False)
        .select_related("current_class")
    )


# =========================================================
# Mixins
# =========================================================
class BursorRequiredMixin(LoginRequiredMixin):
    """
    Allow:
    - linked bursor profile (user.bursoruser), or
    - superuser, or
    - membership in Bursor / Bursar groups
    """

    def dispatch(self, request, *args, **kwargs):
        if not _is_bursor_user(request.user):
            raise PermissionDenied("Only Bursor users may access this page.")
        return super().dispatch(request, *args, **kwargs)


class BursorContextMixin:
    """
    Shared academic context for all Bursor views.
    """

    def get_bursor_context(self) -> dict:
        current_term = _current_term()
        current_session = _current_session()
        return {
            "current_term": current_term,
            "current_session": current_session,
        }

    def add_bursor_context(self, context: dict) -> dict:
        context.update(self.get_bursor_context())
        return context


# =========================================================
# Home
# =========================================================
class BursorHomeView(BursorRequiredMixin, BursorContextMixin, TemplateView):
    template_name = "bursor/home.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        qs_students = Student.objects.filter(current_status="active", completed=False)

        ctx = self.add_bursor_context(ctx)
        ctx["kpi_active_students"] = qs_students.count()
        ctx["kpi_total_classes"] = StudentClass.objects.count()

        current_term = ctx.get("current_term")
        current_session = ctx.get("current_session")
        if current_term and current_session:
            ctx["kpi_term_assigned_students"] = StudentTermAssignment.objects.filter(
                academic_term=current_term,
                academic_session=current_session,
            ).values("student_id").distinct().count()
        else:
            ctx["kpi_term_assigned_students"] = 0

        if Invoice is not None:
            ctx["kpi_total_invoices"] = Invoice.objects.count()
        else:
            ctx["kpi_total_invoices"] = 0

        return ctx


# =========================================================
# Dashboard
# =========================================================
class BursorDashboardView(BursorRequiredMixin, BursorContextMixin, TemplateView):
    template_name = "bursor/dashboard.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx = self.add_bursor_context(ctx)

        qs_students = Student.objects.filter(current_status="active", completed=False)

        ctx["kpi_active_students"] = qs_students.count()
        ctx["kpi_total_classes"] = StudentClass.objects.count()

        current_term = ctx.get("current_term")
        current_session = ctx.get("current_session")

        if current_term and current_session:
            assigned_ids = StudentTermAssignment.objects.filter(
                academic_term=current_term,
                academic_session=current_session,
            ).values_list("student_id", flat=True).distinct()

            ctx["kpi_assigned_students"] = len(set(assigned_ids))
            ctx["kpi_unassigned_students"] = max(
                qs_students.count() - ctx["kpi_assigned_students"],
                0,
            )

            ctx["assignment_labels"] = json.dumps(["Assigned", "Unassigned"])
            ctx["assignment_vals"] = json.dumps([
                ctx["kpi_assigned_students"],
                ctx["kpi_unassigned_students"],
            ])
        else:
            ctx["kpi_assigned_students"] = 0
            ctx["kpi_unassigned_students"] = qs_students.count()
            ctx["assignment_labels"] = json.dumps(["Assigned", "Unassigned"])
            ctx["assignment_vals"] = json.dumps([0, qs_students.count()])

        # Rolling 12-month admissions chart
        today = timezone.localdate()
        first_this_month = _month_start(today)
        month_points = [_shift_month(first_this_month, -i) for i in range(11, -1, -1)]
        start_window = month_points[0]

        admit_rows = (
            qs_students
            .filter(date_of_admission__isnull=False, date_of_admission__gte=start_window)
            .annotate(month=TruncMonth("date_of_admission"))
            .values("month")
            .annotate(total=Count("id"))
            .order_by("month")
        )

        buckets = {}
        for row in admit_rows:
            month_value = row["month"]
            if hasattr(month_value, "date"):
                month_value = month_value.date()
            month_value = month_value.replace(day=1)
            buckets[month_value] = row["total"]

        ctx["months"] = json.dumps([calendar.month_abbr[m.month] for m in month_points])
        ctx["admit_vals"] = json.dumps([buckets.get(m, 0) for m in month_points])

        # Gender distribution
        gender_rows = qs_students.values("gender").annotate(total=Count("id")).order_by()
        ctx["gender_labels"] = json.dumps([
            (row["gender"] or "—").title() for row in gender_rows
        ])
        ctx["gender_vals"] = json.dumps([row["total"] for row in gender_rows])

        # Class distribution
        class_rows = (
            qs_students
            .values("current_class__name")
            .annotate(total=Count("id"))
            .order_by("current_class__name")
        )
        ctx["class_labels"] = json.dumps([
            row["current_class__name"] or "—" for row in class_rows
        ])
        ctx["class_vals"] = json.dumps([row["total"] for row in class_rows])

        return ctx


# =========================================================
# Students
# =========================================================
class StudentListView(BursorRequiredMixin, BursorContextMixin, ListView):
    template_name = "bursor/students/student_list.html"
    context_object_name = "students"
    paginate_by = 50

    def get_queryset(self):
        qs = _student_base_queryset()

        class_id = (self.request.GET.get("class_id") or "").strip()
        if class_id:
            qs = qs.filter(current_class_id=class_id)

        q = (self.request.GET.get("q") or "").strip()
        if q:
            qs = qs.filter(
                Q(firstname__icontains=q)
                | Q(middle_name__icontains=q)
                | Q(surname__icontains=q)
                | Q(admission_number__icontains=q)
            )

        return qs.order_by("surname", "firstname", "id")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx = self.add_bursor_context(ctx)

        full_qs = self.get_queryset()
        agg = full_qs.aggregate(
            overall_total=Count("id"),
            total_male=Count("id", filter=Q(gender="male")),
            total_female=Count("id", filter=Q(gender="female")),
        )

        ctx["overall_total"] = agg["overall_total"] or 0
        ctx["total_male"] = agg["total_male"] or 0
        ctx["total_female"] = agg["total_female"] or 0
        ctx["student_classes"] = StudentClass.objects.all().order_by("name")

        current_term = ctx.get("current_term")
        current_session = ctx.get("current_session")

        page_students = list(ctx["object_list"])
        page_ids = [student.id for student in page_students]

        if current_term and current_session and page_ids:
            assigned_ids = set(
                StudentTermAssignment.objects.filter(
                    academic_term=current_term,
                    academic_session=current_session,
                    student_id__in=page_ids,
                ).values_list("student_id", flat=True)
            )
            ctx["student_term_assignments"] = {sid: True for sid in assigned_ids}
        else:
            ctx["student_term_assignments"] = {}

        ctx["filter_class_id"] = self.request.GET.get("class_id", "")
        ctx["filter_q"] = self.request.GET.get("q", "")
        return ctx


class StudentDetailView(BursorRequiredMixin, BursorContextMixin, DetailView):
    model = Student
    template_name = "bursor/students/student_detail.html"
    context_object_name = "student"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx = self.add_bursor_context(ctx)

        current_session = ctx.get("current_session")

        if current_session:
            ctx["term_assignments"] = StudentTermAssignment.objects.filter(
                student=self.object,
                academic_session=current_session,
            ).select_related("academic_term", "academic_session")
        else:
            ctx["term_assignments"] = StudentTermAssignment.objects.none()

        if Invoice is not None:
            ctx["invoices"] = Invoice.objects.filter(student=self.object).order_by("-id")
        else:
            ctx["invoices"] = []

        if StudentAccount is not None:
            ctx["wallet_account"] = StudentAccount.objects.filter(student=self.object).first()
        else:
            ctx["wallet_account"] = None

        return ctx


# =========================================================
# SMS
# =========================================================
class BursorSendSMSView(BursorRequiredMixin, View):
    template_name = "bursor/sms/send_sms.html"

    def get(self, request):
        context = {
            "students": (
                Student.objects
                .filter(current_status="active", completed=False)
                .select_related("current_class")
                .order_by("surname", "firstname")
            ),
            "classes": StudentClass.objects.all().order_by("name"),
            "staff": (
                Staff.objects.filter(current_status="active").order_by("surname", "firstname")
                if Staff is not None else []
            ),
            "staff_enabled": bool(Staff),
        }
        return render(request, self.template_name, context)

    def post(self, request):
        message_body = (request.POST.get("message") or "").strip()
        recipient_type = (request.POST.get("recipient_type") or "").strip()
        class_id = (request.POST.get("class_id") or "").strip()

        if not message_body:
            messages.error(request, "Message body cannot be empty.")
            return redirect("bursor:bursor_sms_send")

        if recipient_type not in {"students", "staff"}:
            messages.error(request, "Choose a valid recipient group.")
            return redirect("bursor:bursor_sms_send")

        recipients = []

        if recipient_type == "students":
            if class_id:
                student_qs = Student.objects.filter(
                    current_status="active",
                    completed=False,
                    current_class_id=class_id,
                )
            else:
                student_ids = request.POST.getlist("student_ids")
                student_qs = Student.objects.filter(
                    id__in=student_ids,
                    current_status="active",
                    completed=False,
                )

            for student in student_qs:
                for raw in [
                    getattr(student, "guardian1_mobile_number", ""),
                    getattr(student, "guardian2_mobile_number", ""),
                ]:
                    phone = _normalize_tz_phone(raw)
                    if phone:
                        recipients.append({
                            "dest_addr": phone,
                            "first_name": student.firstname or "",
                            "last_name": student.surname or "",
                        })

        if recipient_type == "staff":
            if Staff is None:
                messages.error(request, "Staff directory is not enabled.")
                return redirect("bursor:bursor_sms_send")

            staff_ids = request.POST.getlist("staff_ids")
            staff_qs = Staff.objects.filter(id__in=staff_ids, current_status="active")

            for staff in staff_qs:
                phone = _normalize_tz_phone(getattr(staff, "mobile_number", ""))
                if phone:
                    recipients.append({
                        "dest_addr": phone,
                        "first_name": getattr(staff, "firstname", "") or "",
                        "last_name": getattr(staff, "surname", "") or "",
                    })

        # deduplicate by phone
        deduped = {}
        for item in recipients:
            phone = item.get("dest_addr")
            if phone:
                deduped[phone] = item

        recipients = list(deduped.values())

        if not recipients:
            messages.error(request, "No valid recipients were selected.")
            return redirect("bursor:bursor_sms_send")

        response = send_sms(message_body, recipients)
        if response.get("successful"):
            messages.success(request, f"SMS sent to {len(recipients)} recipient(s).")
        else:
            messages.error(request, response.get("error") or "Failed to send SMS.")

        return redirect("bursor:bursor_sms_send")


class BursorSMSHistoryView(BursorRequiredMixin, ListView):
    template_name = "bursor/sms/sms_history.html"
    context_object_name = "messages"
    paginate_by = 100

    def get_queryset(self):
        return SentSMS.objects.order_by("-sent_date", "-id")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        qs = self.object_list

        ctx["total_sent"] = qs.filter(status__iexact="Sent").count()
        ctx["total_failed"] = qs.exclude(status__iexact="Sent").count()
        ctx["unique_recipients"] = qs.values_list("dest_addr", flat=True).distinct().count()
        return ctx


class BursorSMSBalanceView(BursorRequiredMixin, TemplateView):
    template_name = "bursor/sms/balance.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        result = check_balance()

        data = result.get("data") or {}
        ctx["error"] = result.get("error")
        ctx["balance"] = None if ctx["error"] else data.get("credit_balance", result.get("credit_balance"))
        return ctx


class BursorSMSBulkDeleteView(BursorRequiredMixin, View):
    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        sms_ids = request.POST.getlist("sms_ids")
        if not sms_ids:
            return JsonResponse({"error": "No IDs supplied."}, status=400)

        deleted, _ = SentSMS.objects.filter(id__in=sms_ids).delete()
        messages.success(request, f"Deleted {deleted} message(s).")
        return HttpResponse(status=204)