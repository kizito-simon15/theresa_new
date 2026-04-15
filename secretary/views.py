# secretary/views.py
from __future__ import annotations

import json, calendar, datetime as dt
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import Count, Q
from django.db.models.functions import TruncMonth
from django.http import JsonResponse, HttpResponse
from django.shortcuts import render, redirect
from django.utils import timezone
from django.views import View
from django.views.generic import TemplateView, ListView, DetailView

# local models
from apps.students.models import Student, StudentTermAssignment
from apps.corecode.models import AcademicSession, AcademicTerm, StudentClass

# SMS integration (same one you use elsewhere)
from sms.models import SentSMS
from sms.beem_service import send_sms, check_balance

# Optional Staff (only if the app exists; secretary can SMS staff too)
try:
    from apps.staffs.models import Staff
except ModuleNotFoundError:  # pragma: no cover
    Staff = None


# ────────────────────────────────────────────────────────────────
# Access control
# ────────────────────────────────────────────────────────────────
class SecretaryRequiredMixin(LoginRequiredMixin):
    """
    Allow:
    • users with a Secretary profile (user.secretaryuser) OR
    • superusers (optional) OR
    • users in 'Secretary' group (optional)
    """
    def dispatch(self, request, *args, **kwargs):
        u = request.user
        ok = (
            getattr(u, "secretaryuser", None) is not None
            or u.is_superuser
            or u.groups.filter(name__in=["Secretary"]).exists()
        )
        if not ok:
            raise PermissionDenied("Only Secretary users may access this page.")
        return super().dispatch(request, *args, **kwargs)



# ────────────────────────────────────────────────────────────────
# Home / Dashboard (no finance)
# ────────────────────────────────────────────────────────────────
class SecretaryDashboardView(SecretaryRequiredMixin, TemplateView):
    template_name = "secretary/dashboard.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)

        # Current term & session (also used by topbar)
        term = AcademicTerm.objects.filter(current=True).first()
        sess = AcademicSession.objects.filter(current=True).first()
        ctx["current_term"] = term
        ctx["current_session"] = sess

        # Active students / classes
        qs_students = Student.objects.filter(current_status="active", completed=False)
        ctx["kpi_active_students"] = qs_students.count()
        ctx["kpi_total_classes"] = StudentClass.objects.count()

        # Admissions trend (last 12 months)
        today = timezone.localdate()
        first_this = today.replace(day=1)
        start_win = (first_this - dt.timedelta(days=365)).replace(day=1)
        admit_qs = (
            qs_students.filter(date_of_admission__isnull=False, date_of_admission__gte=start_win)
            .annotate(m=TruncMonth("date_of_admission"))
            .values("m")
            .annotate(total=Count("id"))
        )
        buckets = {row["m"]: row["total"] for row in admit_qs}

        labels, vals = [], []
        for i in range(11, -1, -1):
            m_date = first_this - dt.timedelta(days=30 * i)
            key = m_date.replace(day=1)
            labels.append(calendar.month_abbr[key.month])
            vals.append(buckets.get(key, 0))
        ctx["months"] = json.dumps(labels)
        ctx["admit_vals"] = json.dumps(vals)

        # Gender distribution
        g_rows = qs_students.values("gender").annotate(total=Count("id")).order_by()
        ctx["gender_labels"] = json.dumps([g["gender"].title() if g["gender"] else "—" for g in g_rows])
        ctx["gender_vals"] = json.dumps([g["total"] for g in g_rows])

        # Class distribution
        c_rows = (
            qs_students.values("current_class__name")
            .annotate(total=Count("id"))
            .order_by("current_class__name")
        )
        ctx["class_labels"] = json.dumps([c["current_class__name"] or "—" for c in c_rows])
        ctx["class_vals"] = json.dumps([c["total"] for c in c_rows])

        return ctx

# ────────────────────────────────────────────────────────────────
# Students (READ-ONLY)
# ────────────────────────────────────────────────────────────────
class StudentListView(SecretaryRequiredMixin, ListView):
    template_name = "secretary/students/student_list.html"
    context_object_name = "students"
    paginate_by = 50

    def get_queryset(self):
        qs = Student.objects.filter(completed=False).select_related("current_class")

        class_id = self.request.GET.get("class_id")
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
        base_qs = self.object_list
        page_qs = ctx["students"]

        # KPIs in one shot
        agg = base_qs.aggregate(
            overall_total=Count("id"),
            total_male=Count("id", filter=Q(gender="male")),
            total_female=Count("id", filter=Q(gender="female")),
        )
        ctx["overall_total"] = agg["overall_total"]
        ctx["total_male"] = agg["total_male"]
        ctx["total_female"] = agg["total_female"]

        ctx["student_classes"] = StudentClass.objects.all()

        term = AcademicTerm.objects.filter(current=True).first()
        sess = AcademicSession.objects.filter(current=True).first()
        ctx["current_term"] = term
        ctx["current_session"] = sess

        # Assignment map for current page rows only
        if term and sess and page_qs:
            page_ids = list(page_qs.values_list("id", flat=True))
            assigned_ids = set(
                StudentTermAssignment.objects.filter(
                    academic_term=term, academic_session=sess, student_id__in=page_ids
                ).values_list("student_id", flat=True)
            )
            ctx["student_term_assignments"] = {sid: True for sid in assigned_ids}
        else:
            ctx["student_term_assignments"] = {}

        ctx["filter_class_id"] = self.request.GET.get("class_id", "")
        ctx["filter_q"] = self.request.GET.get("q", "")
        return ctx


class StudentDetailView(SecretaryRequiredMixin, DetailView):
    model = Student
    template_name = "secretary/students/student_detail.html"
    context_object_name = "student"

    def get_context_data(self, **kw):
        ctx = super().get_context_data(**kw)
        current_session = AcademicSession.objects.filter(current=True).first()
        ctx["term_assignments"] = (
            StudentTermAssignment.objects.filter(
                student=self.object, academic_session=current_session
            )
            if current_session
            else StudentTermAssignment.objects.none()
        )
        return ctx


# ────────────────────────────────────────────────────────────────
# SMS — send / history / balance / bulk delete
# ────────────────────────────────────────────────────────────────
class SecretarySendSMSView(SecretaryRequiredMixin, View):
    template_name = "secretary/sms/send.html"

    def get(self, request):
        ctx = {
            "students": Student.objects.filter(current_status="active", completed=False)
                                       .select_related("current_class"),
            "classes": StudentClass.objects.all(),
            "staff": Staff.objects.filter(current_status="active") if Staff else [],
            "staff_enabled": bool(Staff),
        }
        return render(request, self.template_name, ctx)

    def post(self, request):
        msg = (request.POST.get("message") or "").strip()
        rtype = request.POST.get("recipient_type")  # "students" | "staff"
        class_id = request.POST.get("class_id")

        if not msg:
            messages.error(request, "Message body cannot be empty.")
            return redirect("secretary:secretary_sms_send")
        if rtype not in {"students", "staff"}:
            messages.error(request, "Choose a valid recipient group.")
            return redirect("secretary:secretary_sms_send")

        def _tz(n: str) -> str:
            if not n: return ""
            n = str(n).strip()
            if n.startswith("+255"): return n
            digits = "".join(ch for ch in n if ch.isdigit())[-9:]
            return f"+255{digits}" if len(digits) == 9 else ""

        recs = []

        if rtype == "students":
            if class_id:
                students = Student.objects.filter(
                    current_status="active", completed=False, current_class_id=class_id
                )
            else:
                ids = request.POST.getlist("student_ids")
                students = Student.objects.filter(id__in=ids)
            for s in students:
                for raw in (s.guardian1_mobile_number, s.guardian2_mobile_number):
                    phone = _tz(raw or "")
                    if phone:
                        recs.append({
                            "dest_addr": phone,
                            "first_name": s.firstname or "",
                            "last_name":  s.surname or "",
                        })

        elif rtype == "staff":
            if not Staff:
                messages.error(request, "Staff directory is not enabled.")
                return redirect("secretary:secretary_sms_send")
            ids = request.POST.getlist("staff_ids")
            for st in Staff.objects.filter(id__in=ids, current_status="active"):
                phone = _tz(st.mobile_number or "")
                if phone:
                    recs.append({
                        "dest_addr": phone,
                        "first_name": st.firstname or "",
                        "last_name":  st.surname or "",
                    })

        recs = list({r["dest_addr"]: r for r in recs if r.get("dest_addr")}.values())
        if not recs:
            messages.error(request, "No valid recipients were selected.")
            return redirect("secretary:secretary_sms_send")

        resp = send_sms(msg, recs)
        if resp.get("successful"):
            messages.success(request, f"SMS sent to {len(recs)} recipient(s).")
        else:
            messages.error(request, resp.get("error") or "Failed to send SMS.")
        return redirect("secretary:secretary_sms_send")


class SecretarySMSHistoryView(SecretaryRequiredMixin, ListView):
    template_name = "secretary/sms/history.html"
    context_object_name = "messages"
    paginate_by = 100

    def get_queryset(self):
        return SentSMS.objects.order_by("-sent_date")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        qs = self.object_list
        ctx["total_sent"] = qs.filter(status__iexact="Sent").count()
        ctx["unique_recipients"] = qs.values_list("dest_addr", flat=True).distinct().count()
        ctx["total_failed"] = qs.exclude(status__iexact="Sent").count()
        return ctx


class SecretarySMSBalanceView(SecretaryRequiredMixin, TemplateView):
    template_name = "secretary/sms/balance.html"

    def get_context_data(self, **kw):
        ctx = super().get_context_data(**kw)
        res = check_balance()
        ctx["error"] = res.get("error")
        data = res.get("data") or {}
        ctx["balance"] = data.get("credit_balance") if not ctx["error"] else None
        return ctx


class SecretarySMSBulkDeleteView(SecretaryRequiredMixin, View):
    http_method_names = ["post"]
    def post(self, request, *args, **kwargs):
        ids = request.POST.getlist("sms_ids")
        if not ids:
            return JsonResponse({"error": "No IDs supplied."}, status=400)
        deleted, _ = SentSMS.objects.filter(id__in=ids).delete()
        messages.success(request, f"Deleted {deleted} message(s).")
        return HttpResponse(status=204)
