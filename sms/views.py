from __future__ import annotations

from datetime import timedelta
from typing import Dict, List

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin, PermissionRequiredMixin
from django.db import transaction
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.http import require_POST

from apps.corecode.models import StudentClass
from apps.staffs.models import Staff
from apps.students.models import Student

from .beem_service import check_balance, send_sms
from .models import SentSMS


def _normalize_tz_phone(number: str) -> str:
    number = (number or "").strip()
    digits = "".join(ch for ch in number if ch.isdigit())

    if digits.startswith("255") and len(digits) == 12:
        local = digits[3:]
        return f"+{digits}" if local.startswith(("6", "7")) else ""

    if digits.startswith("0") and len(digits) == 10:
        local = digits[1:]
        return f"+255{local}" if local.startswith(("6", "7")) else ""

    if len(digits) == 9 and digits.startswith(("6", "7")):
        return f"+255{digits}"

    return ""


def _collect_guardian_numbers(student: Student) -> List[Dict]:
    recipients: List[Dict] = []

    for raw_number in (
        getattr(student, "guardian1_mobile_number", ""),
        getattr(student, "guardian2_mobile_number", ""),
    ):
        phone = _normalize_tz_phone(raw_number)
        if phone:
            recipients.append(
                {
                    "dest_addr": phone,
                    "first_name": getattr(student, "firstname", "") or "",
                    "last_name": getattr(student, "surname", "") or "",
                    "recipient_type": "guardian",
                }
            )

    return recipients


def _collect_staff_numbers(staff_qs) -> List[Dict]:
    unique: Dict[str, Dict] = {}

    for staff in staff_qs:
        phone = _normalize_tz_phone(getattr(staff, "mobile_number", ""))
        if phone:
            unique[phone] = {
                "dest_addr": phone,
                "first_name": getattr(staff, "firstname", "") or "",
                "last_name": getattr(staff, "surname", "") or "",
                "recipient_type": "staff",
            }

    return list(unique.values())


class SendSMSFormView(LoginRequiredMixin, PermissionRequiredMixin, View):
    permission_required = "sms.send_sms"
    template_name = "sms/send_sms.html"

    def get(self, request):
        context = {
            "students": Student.objects.filter(current_status="active", completed=False),
            "staff": Staff.objects.filter(current_status="active"),
            "classes": StudentClass.objects.all(),
        }
        return render(request, self.template_name, context)

    def post(self, request):
        message = (request.POST.get("message") or "").strip()
        recipient_group = (request.POST.get("recipient_type") or "").strip()

        if not message:
            messages.error(request, "Message body cannot be empty.")
            return redirect("send_sms_form")

        recipients: List[Dict] = []

        if recipient_group == "students":
            class_id = request.POST.get("class_id")
            if class_id:
                class_students = Student.objects.filter(
                    current_status="active",
                    completed=False,
                    current_class_id=class_id,
                )
                for student in class_students:
                    recipients.extend(_collect_guardian_numbers(student))

            selected_student_ids = request.POST.getlist("student_recipients")
            if selected_student_ids:
                selected_students = Student.objects.filter(
                    id__in=selected_student_ids,
                    current_status="active",
                    completed=False,
                )
                for student in selected_students:
                    recipients.extend(_collect_guardian_numbers(student))

        elif recipient_group == "staff":
            selected_staff_ids = request.POST.getlist("staff_recipients")
            staff_qs = Staff.objects.filter(
                id__in=selected_staff_ids,
                current_status="active",
            )
            recipients = _collect_staff_numbers(staff_qs)

        else:
            messages.error(request, "Choose who to send to: Students or Staff.")
            return redirect("send_sms_form")

        recipients = list({r["dest_addr"]: r for r in recipients if r.get("dest_addr")}.values())

        if not recipients:
            messages.error(request, "No valid recipients selected.")
            return redirect("send_sms_form")

        response = send_sms(message, recipients)

        if response.get("successful"):
            messages.success(request, f"SMS sent to {len(recipients)} recipient(s).")
        else:
            messages.error(
                request,
                f"Failed to send SMS: {response.get('error') or response.get('message') or 'Unknown error'}",
            )

        return redirect("send_sms_form")


class SMSHistoryView(LoginRequiredMixin, PermissionRequiredMixin, View):
    permission_required = "sms.view_sentsms"
    template_name = "sms/sms_history.html"

    def get(self, request):
        base_qs = SentSMS.objects.all().order_by("-sent_date")

        total_sms = base_qs.count()
        total_sent = base_qs.filter(status="Sent").count()
        total_failed = base_qs.filter(status="Failed").count()
        unique_recipients = base_qs.values("dest_addr").distinct().count()

        failed_logs = list(
            base_qs.filter(status="Failed").order_by("-sent_date")
        )

        cutoff = timezone.now() - timedelta(days=3)
        recent_sent_qs = (
            base_qs.filter(status="Sent", sent_date__gte=cutoff)
            .order_by("-sent_date")
        )

        seen = set()
        recent_sent_logs = []

        for row in recent_sent_qs:
            key = (
                (row.dest_addr or "").strip(),
                (row.message or "").strip(),
            )
            if key in seen:
                continue
            seen.add(key)
            recent_sent_logs.append(row)

        sms_messages = sorted(
            failed_logs + recent_sent_logs,
            key=lambda x: x.sent_date,
            reverse=True,
        )

        context = {
            "sms_messages": sms_messages,
            "total_sms": total_sms,
            "total_sent": total_sent,
            "total_failed": total_failed,
            "unique_recipients": unique_recipients,
        }
        return render(request, self.template_name, context)


class CheckBalanceView(LoginRequiredMixin, PermissionRequiredMixin, View):
    permission_required = "sms.check_sms_balance"
    template_name = "sms/check_balance.html"

    def get(self, request):
        response = check_balance()

        if "error" in response:
            context = {"error": response["error"]}
        else:
            context = {
                "balance": response.get("data", {}).get("credit_balance", "N/A"),
                "raw_response": response,
            }

        return render(request, self.template_name, context)


@method_decorator(require_POST, name="dispatch")
class DeleteSMSView(LoginRequiredMixin, PermissionRequiredMixin, View):
    permission_required = "sms.delete_sentsms"

    def post(self, request):
        sms_ids = request.POST.getlist("sms_ids")

        if not sms_ids:
            messages.error(request, "No messages selected.")
            return redirect("sms_history")

        with transaction.atomic():
            deleted_count, _ = SentSMS.objects.filter(id__in=sms_ids).delete()

        messages.success(request, f"Deleted {deleted_count} message(s).")
        return redirect("sms_history")


@method_decorator(require_POST, name="dispatch")
class ClearSentSMSView(LoginRequiredMixin, PermissionRequiredMixin, View):
    permission_required = "sms.delete_sentsms"

    def post(self, request):
        with transaction.atomic():
            deleted_count, _ = SentSMS.objects.filter(status="Sent").delete()

        messages.success(request, f"Deleted {deleted_count} sent SMS log(s).")
        return redirect("sms_history")