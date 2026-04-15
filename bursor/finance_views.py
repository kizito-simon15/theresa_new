from __future__ import annotations

from decimal import Decimal
from functools import wraps
from typing import Any

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View
from django.views.generic.edit import DeleteView

from .views import BursorRequiredMixin

try:
    from apps.finance import views as F
except Exception:  # pragma: no cover
    from finance import views as F


# =========================================================
# Helpers
# =========================================================
def _is_bursor_user(user) -> bool:
    if not getattr(user, "is_authenticated", False):
        return False
    return (
        getattr(user, "bursoruser", None) is not None
        or getattr(user, "is_superuser", False)
        or user.groups.filter(name__in=["Bursor", "Bursar"]).exists()
    )


def bursor_required(func):
    @wraps(func)
    @login_required
    def _wrapped(request, *args, **kwargs):
        if not _is_bursor_user(request.user):
            raise PermissionDenied("Only Bursor users may access this page.")
        return func(request, *args, **kwargs)

    return _wrapped


def _safe_next(request) -> str:
    nxt = (request.POST.get("next") or request.GET.get("next") or "").strip()
    if nxt and url_has_allowed_host_and_scheme(
        url=nxt,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return nxt
    return ""


def _reverse_bursor(name: str, **kwargs) -> str:
    return reverse(name, kwargs=kwargs or None)


def _can_manage_salary_approval(user, approval=None) -> bool:
    if getattr(user, "is_superuser", False):
        return True
    if user.has_perm("bursor.change_salaryapproval"):
        return True
    if approval is not None and getattr(approval, "approver_id", None) == getattr(user, "id", None):
        return True
    return False


# =========================================================
# Permission remap for CBVs inherited from finance app
# =========================================================
class PermissionAppRemapMixin:
    """
    Remap finance.* permissions to bursor.* so Bursor users can use
    wrapped finance views without needing finance permissions directly.
    """

    def _remap_permissions(self):
        req = getattr(self, "permission_required", None)
        if not req:
            return

        if isinstance(req, str):
            reqs = [req]
        else:
            reqs = list(req)

        self.permission_required = tuple(
            perm.replace("finance.", "bursor.") if isinstance(perm, str) and perm.startswith("finance.") else perm
            for perm in reqs
        )

    def dispatch(self, request, *args, **kwargs):
        self._remap_permissions()
        return super().dispatch(request, *args, **kwargs)


class BursorFinanceMixin(PermissionAppRemapMixin, BursorRequiredMixin):
    """
    Bursor area should be gated by BursorRequiredMixin.
    Do not let inherited finance PermissionRequiredMixin block valid bursor users.
    """

    def has_permission(self):
        return True


class BursorSuccessUrlMixin:
    success_url_name: str = ""

    def get_success_url(self):
        nxt = _safe_next(self.request)
        if nxt:
            return nxt
        if self.success_url_name:
            return _reverse_bursor(self.success_url_name)
        return super().get_success_url()


# =========================================================
# Finance landing
# =========================================================
class SelectLinkView(BursorFinanceMixin, F.SelectLinkView):
    template_name = "finance/select_link.html"


# =========================================================
# Budget
# =========================================================
class BudgetDashboardView(BursorFinanceMixin, F.BudgetDashboardView):
    template_name = "bursor/finance/budget_dashboard.html"


class BudgetListView(BursorFinanceMixin, F.BudgetListView):
    template_name = "bursor/finance/budget_list.html"


class BudgetCreateView(BursorSuccessUrlMixin, BursorFinanceMixin, F.BudgetCreateView):
    template_name = "bursor/finance/budget_form.html"
    success_url_name = "bursor:bursor_budget_list"


class BudgetUpdateView(BursorSuccessUrlMixin, BursorFinanceMixin, F.BudgetUpdateView):
    template_name = "bursor/finance/budget_form.html"
    success_url_name = "bursor:bursor_budget_list"


class BudgetDeleteView(BursorSuccessUrlMixin, BursorFinanceMixin, F.BudgetDeleteView):
    template_name = "finance/budget/budget_confirm_delete.html"
    success_url_name = "bursor:bursor_budget_list"

    def delete(self, request, *args, **kwargs):
        self.object = self.get_object()
        if getattr(self.object, "salary_invoices", None) and self.object.salary_invoices.exists():
            messages.error(request, "Cannot delete – salary invoices exist.")
            return redirect(self.get_success_url())

        messages.success(request, "Budget removed.")
        return DeleteView.delete(self, request, *args, **kwargs)


# =========================================================
# School Fees
# =========================================================
class SchoolFeesListView(BursorFinanceMixin, F.SchoolFeesListView):
    template_name = "bursor/finance/schoolfees_list.html"


class SchoolFeesCreateView(BursorSuccessUrlMixin, BursorFinanceMixin, F.SchoolFeesCreateView):
    template_name = "bursor/finance/schoolfees_form.html"
    success_url_name = "bursor:bursor_schoolfees_list"


class SchoolFeesUpdateView(BursorSuccessUrlMixin, BursorFinanceMixin, F.SchoolFeesUpdateView):
    template_name = "bursor/finance/schoolfees_form.html"
    success_url_name = "bursor:bursor_schoolfees_list"


class SchoolFeesDeleteView(BursorSuccessUrlMixin, BursorFinanceMixin, F.SchoolFeesDeleteView):
    template_name = "bursor/finance/schoolfees_confirm_delete.html"
    success_url_name = "bursor:bursor_schoolfees_list"

    def delete(self, request, *args, **kwargs):
        self.object = self.get_object()
        if getattr(self.object, "invoices", None) and self.object.invoices.exists():
            messages.error(request, "Cannot delete – invoices exist.")
            return redirect(self.get_success_url())

        messages.success(request, "School-fees entry removed.")
        return DeleteView.delete(self, request, *args, **kwargs)


# =========================================================
# Salary Invoices
# =========================================================
class SalaryInvoiceListView(BursorFinanceMixin, F.SalaryInvoiceListView):
    template_name = "bursor/finance/salaryinvoice_list.html"


class SalaryInvoiceDetailView(BursorFinanceMixin, F.SalaryInvoiceDetailView):
    template_name = "bursor/finance/salaryinvoice_detail.html"


class SalaryInvoiceCreateView(BursorSuccessUrlMixin, BursorFinanceMixin, F.SalaryInvoiceCreateView):
    template_name = "bursor/finance/salaryinvoice_form.html"
    success_url_name = "bursor:bursor_salaryinvoice_list"


class SalaryInvoiceUpdateView(BursorSuccessUrlMixin, BursorFinanceMixin, F.SalaryInvoiceUpdateView):
    template_name = "bursor/finance/salaryinvoice_form.html"
    success_url_name = "bursor:bursor_salaryinvoice_list"


class SalaryInvoiceDeleteView(BursorSuccessUrlMixin, BursorFinanceMixin, F.SalaryInvoiceDeleteView):
    template_name = "bursor/finance/salary_confirm_delete.html"
    success_url_name = "bursor:bursor_salaryinvoice_list"


@bursor_required
def staff_defaults(request: HttpRequest, pk: int) -> JsonResponse:
    return F.staff_defaults(request, pk)


@bursor_required
def print_pdf(request: HttpRequest) -> HttpResponse:
    qs = F.SalaryInvoice.objects.all()
    if month := request.GET.get("month"):
        try:
            from datetime import datetime
            month_dt = datetime.strptime(month, "%Y-%m")
            qs = qs.filter(month__year=month_dt.year, month__month=month_dt.month)
        except ValueError:
            pass

    pdf = F._render_pdf("bursor/finance/salary_pdf_template.html", {"invoices": qs})
    if not pdf:
        return HttpResponse("PDF generation failed.", status=500)
    return HttpResponse(pdf, content_type="application/pdf")


@bursor_required
def save_pdf(request: HttpRequest) -> HttpResponse:
    pdf = F._render_pdf(
        "bursor/finance/salary_pdf_template.html",
        {"invoices": F.SalaryInvoice.objects.all()},
    )
    if not pdf:
        return HttpResponse("PDF generation failed.", status=500)

    response = HttpResponse(pdf, content_type="application/pdf")
    response["Content-Disposition"] = "attachment; filename=salary_invoices.pdf"
    return response


# =========================================================
# Salary Approvals
# =========================================================
class SalaryApprovalListView(BursorFinanceMixin, F.SalaryApprovalListView):
    template_name = "finance/salary_approvals/list.html"


class SalaryApprovalDetailView(BursorFinanceMixin, F.SalaryApprovalDetailView):
    template_name = "finance/salary_approvals/detail.html"


class SalaryApprovalActionView(BursorRequiredMixin, View):
    def post(self, request: HttpRequest, pk: int, *args, **kwargs) -> HttpResponse:
        action = (request.POST.get("action") or request.POST.get("decision") or "").lower().strip()
        comment = (request.POST.get("comment") or "").strip()

        with transaction.atomic():
            approval = (
                F.SalaryApproval.objects
                .select_for_update()
                .select_related("invoice", "approver")
                .get(pk=pk)
            )

            if not _can_manage_salary_approval(request.user, approval):
                if F._wants_json(request):
                    return JsonResponse({"ok": False, "error": "Forbidden"}, status=403)
                messages.error(request, "You are not allowed to act on this approval.")
                return redirect("bursor:bursor_salaryapproval_detail", pk=pk)

            try:
                current_fp = approval.invoice.fingerprint()
            except Exception:
                current_fp = ""

            if getattr(approval, "slip_fingerprint", "") and current_fp and approval.slip_fingerprint != current_fp:
                approval.status = F.SalaryApprovalStatus.PENDING
                approval.decided_at = None
                approval.comment = (approval.comment or "")[:240]
                approval.slip_fingerprint = current_fp
                approval.save(update_fields=["status", "decided_at", "comment", "slip_fingerprint"])

                if F._wants_json(request):
                    return JsonResponse({"ok": False, "error": "Slip changed; approval reset."}, status=409)

                messages.warning(request, "Slip changed. Approval reset to PENDING.")
                return redirect("bursor:bursor_salaryapproval_detail", pk=pk)

            if approval.status in (F.SalaryApprovalStatus.APPROVED, F.SalaryApprovalStatus.REJECTED):
                msg = "Already decided."
                if F._wants_json(request):
                    return JsonResponse(
                        {"ok": False, "message": msg, "status": approval.status},
                        status=409,
                    )
                messages.info(request, msg)
                return redirect("bursor:bursor_salaryapproval_detail", pk=pk)

            if action == "approve":
                approval.status = F.SalaryApprovalStatus.APPROVED
            elif action == "reject":
                approval.status = F.SalaryApprovalStatus.REJECTED
            else:
                if F._wants_json(request):
                    return JsonResponse({"ok": False, "error": "Invalid action"}, status=400)
                messages.error(request, "Invalid action.")
                return redirect("bursor:bursor_salaryapproval_detail", pk=pk)

            approval.decided_at = timezone.now()
            if comment:
                approval.comment = ((approval.comment or "") + ("\n" if approval.comment else "") + comment)[:250]
            if not getattr(approval, "slip_fingerprint", "") and current_fp:
                approval.slip_fingerprint = current_fp
            approval.save(update_fields=["status", "decided_at", "comment", "slip_fingerprint"])

        if F._wants_json(request):
            return JsonResponse(
                {"ok": True, "status": approval.status, "decided_at": approval.decided_at.isoformat()}
            )

        messages.success(request, f"Salary slip {action}d.")
        return redirect("bursor:bursor_salaryapproval_detail", pk=pk)


class SalaryApprovalBulkActionView(BursorFinanceMixin, F.SalaryApprovalBulkActionView):
    @transaction.atomic
    def post(self, request: HttpRequest, *args, **kwargs):
        action = (request.POST.get("action") or "").lower().strip()
        ids = request.POST.getlist("ids")
        comment = (request.POST.get("comment") or "").strip()

        if action not in {"approve", "reject"}:
            return JsonResponse({"ok": False, "error": "Invalid action"}, status=400)

        qs = F.SalaryApproval.objects.filter(
            pk__in=ids,
            status=F.SalaryApprovalStatus.PENDING,
        )
        now = timezone.now()
        changed = 0

        for approval in qs.select_for_update().select_related("invoice"):
            try:
                current_fp = approval.invoice.fingerprint()
            except Exception:
                current_fp = ""

            if approval.slip_fingerprint and current_fp and approval.slip_fingerprint != current_fp:
                approval.status = F.SalaryApprovalStatus.PENDING
                approval.decided_at = None
                approval.slip_fingerprint = current_fp
                approval.save(update_fields=["status", "decided_at", "slip_fingerprint"])
                continue

            approval.status = (
                F.SalaryApprovalStatus.APPROVED
                if action == "approve"
                else F.SalaryApprovalStatus.REJECTED
            )
            approval.decided_at = now
            if comment:
                approval.comment = ((approval.comment or "") + ("\n" if approval.comment else "") + comment)[:250]
            if not approval.slip_fingerprint and current_fp:
                approval.slip_fingerprint = current_fp
            approval.save(update_fields=["status", "decided_at", "comment", "slip_fingerprint"])
            changed += 1

        if F._wants_json(request):
            return JsonResponse({"ok": True, "changed": changed})

        messages.success(request, f"{changed} approval(s) {action}d.")
        return redirect("bursor:bursor_salaryapproval_list")


@bursor_required
def salary_approval_stats(request: HttpRequest) -> HttpResponse:
    if request.user.has_perm("bursor.change_salaryapproval") or request.user.is_superuser:
        qs = F.SalaryApproval.objects.all()
    else:
        qs = F.SalaryApproval.objects.filter(approver=request.user)

    data = qs.aggregate(
        pending=Count("id", filter=Q(status=F.SalaryApprovalStatus.PENDING)),
        approved=Count("id", filter=Q(status=F.SalaryApprovalStatus.APPROVED)),
        rejected=Count("id", filter=Q(status=F.SalaryApprovalStatus.REJECTED)),
    )
    return JsonResponse({k: int(v or 0) for k, v in data.items()})


@bursor_required
def salary_slip_view(request: HttpRequest, pk: int) -> HttpResponse:
    return F.salary_slip_view(request, pk)


@bursor_required
def generate_salary_slip(request: HttpRequest, pk: int) -> HttpResponse:
    return F.generate_salary_slip(request, pk)


# =========================================================
# Invoices
# =========================================================
class InvoiceListView(BursorFinanceMixin, F.InvoiceListView):
    template_name = "bursor/finance/invoice_list.html"


class InvoiceCreateView(BursorSuccessUrlMixin, BursorFinanceMixin, F.InvoiceCreateView):
    template_name = "bursor/finance/invoice_form.html"
    success_url_name = "bursor:bursor_invoice_list"


class InvoiceUpdateView(BursorSuccessUrlMixin, BursorFinanceMixin, F.InvoiceUpdateView):
    template_name = "bursor/finance/invoice_form.html"
    success_url_name = "bursor:bursor_invoice_list"


class InvoiceDetailView(BursorFinanceMixin, F.InvoiceDetailView):
    template_name = "bursor/finance/invoice_detail.html"


class InvoiceDeleteView(BursorSuccessUrlMixin, BursorFinanceMixin, F.InvoiceDeleteView):
    template_name = "bursor/finance/invoice_confirm_delete.html"
    success_url_name = "bursor:bursor_invoice_list"


class InvoiceToggleStatusView(BursorFinanceMixin, F.InvoiceToggleStatusView):
    def post(self, request, pk):
        invoice = get_object_or_404(F.Invoice, pk=pk)
        action = request.POST.get("action")

        if action == "close":
            if F._invoice_balance(invoice) <= 0:
                invoice.status = "CLOSED"
                invoice.is_closed = True
                invoice.save(update_fields=["status", "is_closed"])
                messages.success(request, "Invoice marked as CLOSED.")
            else:
                messages.error(request, "Cannot close: balance still due.")
        elif action == "reopen":
            invoice.status = "ACTIVE"
            invoice.is_closed = False
            invoice.save(update_fields=["status", "is_closed"])
            messages.success(request, "Invoice REOPENED.")

        return redirect("bursor:bursor_invoice_detail", pk=invoice.pk)


class InvoiceInlineDeleteView(BursorFinanceMixin, F.InvoiceInlineDeleteView):
    def post(self, request, pk):
        invoice = get_object_or_404(F.Invoice, pk=pk)
        pivot_pk = request.POST.get("pivot") or pk

        if invoice.is_closed:
            messages.error(request, "Closed invoices can’t be deleted.")
            return redirect("bursor:bursor_invoice_detail", pk=pivot_pk)

        invoice.delete()
        messages.success(request, "Invoice deleted.")

        if str(pivot_pk) == str(pk):
            return redirect("bursor:bursor_invoice_list")
        return redirect("bursor:bursor_invoice_detail", pk=pivot_pk)


class ReceiptInlineDeleteView(BursorFinanceMixin, F.ReceiptInlineDeleteView):
    def post(self, request, pk):
        receipt = get_object_or_404(F.Receipt, pk=pk)
        invoice = receipt.invoice
        receipt.delete()
        messages.success(request, "Receipt deleted.")

        if invoice:
            return redirect("bursor:bursor_invoice_detail", pk=invoice.pk)
        return redirect("bursor:bursor_invoice_list")


@bursor_required
def invoice_apply_wallet(request: HttpRequest, pk: int):
    return F.invoice_apply_wallet(request, pk)


# =========================================================
# Receipts / Advance Receipts
# =========================================================
class ReceiptCreateView(BursorFinanceMixin, F.ReceiptCreateView):
    template_name = "bursor/finance/receipt_form.html"

    def get_success_url(self):
        target = getattr(self, "invoice", None) or getattr(self.object, "invoice", None)
        if target:
            return _reverse_bursor("bursor:bursor_invoice_detail", pk=target.pk)
        return _reverse_bursor("bursor:bursor_invoice_list")


class ReceiptUpdateView(BursorFinanceMixin, F.ReceiptUpdateView):
    template_name = "bursor/finance/receipt_form.html"

    def get_success_url(self):
        invoice = getattr(self.object, "invoice", None)
        if invoice:
            return _reverse_bursor("bursor:bursor_invoice_detail", pk=invoice.pk)
        return _reverse_bursor("bursor:bursor_invoice_list")


class ReceiptDeleteView(BursorFinanceMixin, F.ReceiptDeleteView):
    template_name = "finance/receipt_confirm_delete.html"

    def get_success_url(self):
        invoice = getattr(self.object, "invoice", None)
        if invoice:
            return _reverse_bursor("bursor:bursor_invoice_detail", pk=invoice.pk)
        return _reverse_bursor("bursor:bursor_invoice_list")


class StudentReceiptCreateView(BursorFinanceMixin, F.StudentReceiptCreateView):
    template_name = "finance/student_receipt.html"

    def get_success_url(self):
        return _reverse_bursor("bursor:bursor_invoice_list")


class ReceiptReassignView(BursorFinanceMixin, F.ReceiptReassignView):
    template_name = "finance/receipt_reassign.html"

    @transaction.atomic
    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        receipt = self._get_receipt(**kwargs)
        old_invoice = receipt.invoice

        if not old_invoice:
            if F._wants_json(request):
                return JsonResponse({"ok": False, "error": "Receipt has no invoice"}, status=400)
            messages.error(request, "Receipt has no invoice.")
            return redirect("bursor:bursor_invoice_list")

        new_invoice_id = request.POST.get("invoice_id") or request.POST.get("new_invoice_id")
        if not new_invoice_id or not str(new_invoice_id).isdigit():
            if F._wants_json(request):
                return JsonResponse({"ok": False, "error": "Missing invoice_id"}, status=400)
            messages.error(request, "Please select a target invoice.")
            return redirect(request.path)

        new_invoice = get_object_or_404(
            F.Invoice.objects.select_related("student", "session", "installment"),
            pk=int(new_invoice_id),
        )

        if new_invoice.student_id != old_invoice.student_id:
            if F._wants_json(request):
                return JsonResponse(
                    {"ok": False, "error": "Target invoice must belong to the same student"},
                    status=400,
                )
            messages.error(request, "Target invoice must belong to the same student.")
            return redirect(request.path)

        if new_invoice.pk == old_invoice.pk:
            if F._wants_json(request):
                return JsonResponse({"ok": True, "message": "Receipt already belongs to this invoice."})
            messages.info(request, "Receipt already belongs to the selected invoice.")
            return redirect("bursor:bursor_invoice_detail", pk=new_invoice.pk)

        student = new_invoice.student
        receipt.invoice = new_invoice
        receipt.save()

        try:
            F.InvoiceAllocator(student).recompute_previous_balance_fields()
        except Exception:
            F.logger.exception("Failed to recompute previous-balance fields after receipt reassign")

        if F._wants_json(request):
            return JsonResponse(
                {
                    "ok": True,
                    "receipt_id": receipt.id,
                    "old_invoice_id": old_invoice.id,
                    "new_invoice_id": new_invoice.id,
                    "redirect_url": _reverse_bursor("bursor:bursor_invoice_detail", pk=new_invoice.pk),
                }
            )

        messages.success(request, f"Receipt reassigned to invoice {new_invoice.invoice_number}.")
        return redirect("bursor:bursor_invoice_detail", pk=new_invoice.pk)


class ReceiptUnlinkView(BursorFinanceMixin, F.ReceiptUnlinkView):
    template_name = "finance/receipt_unlink_confirm.html"

    @transaction.atomic
    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        receipt = self._get_receipt(**kwargs)
        old_invoice_id = receipt.invoice_id
        old_invoice = receipt.invoice
        student = getattr(old_invoice, "student", None)

        if not old_invoice_id:
            if F._wants_json(request):
                return JsonResponse({"ok": False, "error": "Receipt already unlinked"}, status=409)
            messages.info(request, "Receipt already unlinked.")
            return redirect("bursor:bursor_invoice_list")

        if receipt.payment_method == "CREDIT":
            if F._wants_json(request):
                return JsonResponse(
                    {"ok": False, "error": "CREDIT receipts cannot be unlinked from invoices."},
                    status=400,
                )
            messages.error(request, "CREDIT receipts cannot be unlinked from invoices.")
            return redirect("bursor:bursor_invoice_detail", pk=old_invoice_id)

        try:
            for adv in receipt.generated_advances.all():
                adv.delete()
        except Exception:
            pass

        receipt.invoice = None
        receipt.save()

        if student:
            try:
                F.InvoiceAllocator(student).recompute_previous_balance_fields()
            except Exception:
                F.logger.exception("Failed to recompute previous-balance fields after receipt unlink")

        if F._wants_json(request):
            return JsonResponse(
                {
                    "ok": True,
                    "receipt_id": receipt.id,
                    "old_invoice_id": old_invoice_id,
                    "redirect_url": _reverse_bursor("bursor:bursor_invoice_list"),
                }
            )

        messages.success(request, "Receipt unlinked from invoice.")
        return redirect("bursor:bursor_invoice_list")


class AdvanceReceiptListView(BursorFinanceMixin, F.AdvanceReceiptListView):
    template_name = "bursor/finance/advance_receipt_list.html"


class AdvanceReceiptCreateView(BursorFinanceMixin, F.AdvanceReceiptCreateView):
    template_name = "bursor/finance/advance_receipt_form.html"

    def get_success_url(self):
        nxt = _safe_next(self.request)
        if nxt:
            return nxt

        if getattr(self, "object", None) and getattr(self.object, "student_id", None):
            try:
                return _reverse_bursor("bursor:bursor_wallet_history", pk=self.object.student_id)
            except NoReverseMatch:
                pass

        return _reverse_bursor("bursor:bursor_invoice_list")


class WalletHistoryView(BursorFinanceMixin, F.WalletHistoryView):
    template_name = "finance/wallet_history.html"


# =========================================================
# AJAX / JSON helpers
# =========================================================
@bursor_required
def eligible_students(request: HttpRequest) -> JsonResponse:
    return F.eligible_students(request)


@bursor_required
def school_fees_options(request: HttpRequest) -> JsonResponse:
    return F.school_fees_options(request)


@bursor_required
def last_school_fees(request: HttpRequest) -> JsonResponse:
    return F.last_school_fees(request)


@bursor_required
def student_search(request: HttpRequest) -> JsonResponse:
    return F.student_search(request)


@bursor_required
def get_school_fees(request: HttpRequest) -> JsonResponse:
    return F.get_school_fees(request)


@bursor_required
def get_student_class(request: HttpRequest) -> JsonResponse:
    return F.get_student_class(request)


@bursor_required
def get_student_balance(request: HttpRequest) -> JsonResponse:
    return F.get_student_balance(request)


@bursor_required
def get_remaining_balance(request: HttpRequest) -> JsonResponse:
    return F.get_remaining_balance(request)


@bursor_required
def get_uniform_price(request: HttpRequest) -> JsonResponse:
    return F.get_uniform_price(request)


@bursor_required
def student_info_api(request: HttpRequest, student_id: int) -> JsonResponse:
    return F.student_info_api(request, student_id)


# =========================================================
# Invoice / Receipt print + PDF
# =========================================================
@bursor_required
def invoice_view(request: HttpRequest, pk: int) -> HttpResponse:
    invoice = get_object_or_404(F.Invoice, pk=pk)
    return render(request, "bursor/finance/invoice_print.html", F._invoice_pdf_ctx(invoice))


@bursor_required
def generate_invoice(request: HttpRequest, pk: int) -> HttpResponse:
    invoice = get_object_or_404(F.Invoice, pk=pk)
    ctx = F._invoice_pdf_ctx(invoice)
    pdf = F._render_pdf("finance/invoice_pdf_template.html", ctx)
    if not pdf:
        return HttpResponse("PDF generation failed.", status=500)

    response = HttpResponse(pdf, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename=invoice_{invoice.invoice_number}.pdf'
    return response


@bursor_required
def receipt_view(request: HttpRequest, receipt_id: int) -> HttpResponse:
    receipt = get_object_or_404(F.Receipt, pk=receipt_id)
    return render(request, "bursor/finance/receipt_print.html", {"receipt": receipt})


@bursor_required
def generate_receipt(request: HttpRequest, pk: int) -> HttpResponse:
    receipt = get_object_or_404(F.Receipt, pk=pk)
    pdf = F._render_pdf("bursor/finance/receipt_pdf_template.html", {"receipt": receipt})
    if not pdf:
        return HttpResponse("PDF generation failed.", status=500)

    response = HttpResponse(pdf, content_type="application/pdf")
    response["Content-Disposition"] = (
        f'attachment; filename=receipt_{getattr(receipt, "receipt_number", receipt.id)}.pdf'
    )
    return response


# =========================================================
# Uniforms / Student Uniforms
# =========================================================
@bursor_required
def uniform_list(request: HttpRequest) -> HttpResponse:
    session, _, _ = F._current_cycle()
    session_id = request.GET.get("session") or getattr(session, "id", None)
    class_id = request.GET.get("class")

    sessions = F.AcademicSession.objects.all()
    classes = F.StudentClass.objects.all()

    uniforms_qs = F.Uniform.objects.none()
    if session_id:
        uniforms_qs = F.Uniform.objects.filter(session_id=session_id)
        if class_id:
            uniforms_qs = uniforms_qs.filter(student_class_id=class_id)
        uniforms_qs = uniforms_qs.select_related(
            "student",
            "student_class",
            "uniform_type",
        ).order_by("student__surname", "student__firstname", "student_class__name")

    summary: dict[str, dict[str, Any]] = {}
    for uniform in uniforms_qs:
        key = f"{uniform.student_id}_{uniform.student_class_id}"
        row = summary.setdefault(
            key,
            {
                "student": uniform.student,
                "student_class": uniform.student_class.name if uniform.student_class else "",
                "total_payable": Decimal("0.00"),
                "total_paid": Decimal("0.00"),
                "balance": Decimal("0.00"),
                "types_bought": [],
                "student_uniform_id": None,
            },
        )
        row["total_payable"] += Decimal(uniform.price or 0)
        row["types_bought"].append(
            {"type": uniform.uniform_type.name, "qty": uniform.quantity, "id": str(uniform.id)}
        )

    payments = F.StudentUniform.objects.filter(session_id=session_id).select_related("student", "student_class")
    for payment in payments:
        key = f"{payment.student_id}_{payment.student_class_id}"
        if key in summary:
            summary[key]["total_paid"] += Decimal(payment.amount or 0)
            summary[key]["student_uniform_id"] = str(payment.id)

    for row in summary.values():
        row["balance"] = F._r2(row["total_payable"] - row["total_paid"])

    return render(
        request,
        "finance/uniform_list.html",
        {
            "uniform_data": summary,
            "sessions": sessions,
            "selected_session": F.AcademicSession.objects.filter(id=session_id).first(),
            "student_classes": classes,
            "selected_class_id": class_id,
        },
    )


@bursor_required
def student_uniform_list(request: HttpRequest) -> HttpResponse:
    qs = F.StudentUniform.objects.select_related(
        "student",
        "student_class",
        "session",
        "term",
    ).order_by("student__surname", "student__firstname", "-id")

    if sid := request.GET.get("session"):
        qs = qs.filter(session_id=sid)
    if tid := request.GET.get("term"):
        qs = qs.filter(term_id=tid)
    if cid := request.GET.get("class"):
        qs = qs.filter(student_class_id=cid)

    ctx = {
        "payments": qs,
        "sessions": F.AcademicSession.objects.all(),
        "terms": F.AcademicTerm.objects.all(),
        "student_classes": F.StudentClass.objects.all(),
        "selected_session": request.GET.get("session", ""),
        "selected_term": request.GET.get("term", ""),
        "selected_class": request.GET.get("class", ""),
    }
    return render(request, "finance/student_uniform_list.html", ctx)


@bursor_required
def uniform_create(request: HttpRequest) -> HttpResponse:
    formset = F.UniformFormSet(request.POST or None)

    if request.method == "POST" and formset.is_valid():
        session, term, _ = F._current_cycle()
        for form in formset:
            if form.cleaned_data:
                obj = form.save(commit=False)
                obj.session = session
                obj.term = term
                obj.save()

        messages.success(request, "Uniform entries created.")
        return redirect("bursor:bursor_uniform_list")

    student_class_map = {
        str(student.id): str(student.current_class_id)
        for student in F.Student.objects.filter(
            current_status="active",
            completed=False,
            current_class__isnull=False,
        )
    }
    prices = {str(ut.id): float(ut.price) for ut in F.UniformType.objects.all()}

    return render(
        request,
        "finance/uniform_form.html",
        {
            "formset": formset,
            "is_update": False,
            "student_class_map": student_class_map,
            "uniform_type_prices": prices,
        },
    )


@bursor_required
def uniform_detail(request: HttpRequest, student_id: int) -> HttpResponse:
    session, term, _ = F._current_cycle()
    student = get_object_or_404(F.Student, pk=student_id)

    uniforms = F.Uniform.objects.filter(
        student=student,
        **({"session": session} if session else {}),
    ).select_related("uniform_type").order_by("uniform_type__name")

    total_payable = sum((Decimal(u.price or 0) for u in uniforms), Decimal("0.00"))
    total_paid = (
        F.StudentUniform.objects.filter(student=student, **({"session": session} if session else {}))
        .aggregate(t=Sum("amount"))["t"]
        or Decimal("0.00")
    )
    balance = F._r2(total_payable - total_paid)

    return render(
        request,
        "finance/uniform_detail.html",
        {
            "student": student,
            "uniforms": uniforms,
            "total_used": F._r2(total_payable),
            "total_paid": F._r2(total_paid),
            "balance": balance,
            "session": session,
            "term": term,
        },
    )


@bursor_required
def uniform_update(request: HttpRequest, pk: int) -> HttpResponse:
    uniform = get_object_or_404(F.Uniform, pk=pk)
    form = F.UniformForm(request.POST or None, instance=uniform)

    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Uniform updated.")
        return redirect("bursor:bursor_uniform_list")

    prices = {str(ut.id): float(ut.price) for ut in F.UniformType.objects.all()}
    return render(
        request,
        "finance/uniform_update.html",
        {"form": form, "uniform_type_prices": prices},
    )


@bursor_required
def uniform_delete(request: HttpRequest, pk: int) -> HttpResponse:
    uniform = get_object_or_404(F.Uniform, pk=pk)

    if request.method == "POST":
        uniform.delete()
        messages.success(request, "Uniform deleted.")
        return redirect("bursor:bursor_uniform_list")

    return render(request, "finance/uniform_confirm_delete.html", {"uniform": uniform})


@bursor_required
def student_uniform_create(request: HttpRequest, student_id: int) -> HttpResponse:
    student = get_object_or_404(F.Student, pk=student_id)
    student_class_id = request.GET.get("class") or getattr(student.current_class, "id", None)
    student_class = get_object_or_404(F.StudentClass, pk=student_class_id)

    session, term, _ = F._current_cycle()
    payment = F.StudentUniform.objects.filter(
        student=student,
        session=session,
        term=term,
        student_class=student_class,
    ).first()

    form = F.StudentUniformForm(request.POST or None, instance=payment)
    if request.method == "POST" and form.is_valid():
        obj = form.save(commit=False)
        obj.student = student
        obj.session = session
        obj.term = term
        obj.student_class = student_class
        obj.save()

        messages.success(request, "Payment recorded.")
        return redirect("bursor:bursor_uniform_list")

    return render(
        request,
        "finance/student_uniform_form.html",
        {"form": form, "student": student, "student_class": student_class},
    )


@bursor_required
def student_uniform_update(request: HttpRequest, pk: int) -> HttpResponse:
    payment = get_object_or_404(F.StudentUniform, pk=pk)
    form = F.StudentUniformForm(request.POST or None, instance=payment)

    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Payment updated.")
        return redirect("bursor:bursor_uniform_list")

    return render(
        request,
        "finance/student_uniform_form.html",
        {"form": form, "student": payment.student, "student_class": payment.student_class},
    )


@bursor_required
def student_uniform_delete(request: HttpRequest, pk: int) -> HttpResponse:
    payment = get_object_or_404(F.StudentUniform, pk=pk)

    if request.method == "POST":
        payment.delete()
        messages.success(request, "Payment deleted.")
        return redirect("bursor:bursor_uniform_list")

    return render(
        request,
        "finance/student_uniform_confirm_delete.html",
        {"student_uniform": payment},
    )


class UniformTypeListView(BursorFinanceMixin, F.UniformTypeListView):
    template_name = "finance/uniformtype_list.html"


class UniformTypeCreateView(BursorSuccessUrlMixin, BursorFinanceMixin, F.UniformTypeCreateView):
    template_name = "finance/uniformtype_form.html"
    success_url_name = "bursor:bursor_uniformtype_list"


class UniformTypeUpdateView(BursorSuccessUrlMixin, BursorFinanceMixin, F.UniformTypeUpdateView):
    template_name = "finance/uniformtype_form.html"
    success_url_name = "bursor:bursor_uniformtype_list"


class UniformTypeDeleteView(BursorSuccessUrlMixin, BursorFinanceMixin, F.UniformTypeDeleteView):
    template_name = "finance/uniformtype_confirm_delete.html"
    success_url_name = "bursor:bursor_uniformtype_list"