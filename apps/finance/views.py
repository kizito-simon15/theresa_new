from __future__ import annotations

import csv
import io
import logging
from collections import OrderedDict, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Iterable, Optional, List, Dict

from django.apps import apps
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin, PermissionRequiredMixin
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, DecimalField, Prefetch, Q, Sum, Value
from django.db.models.functions import Coalesce, Lower
from django.db.models.query import QuerySet
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseRedirect,
    JsonResponse,
    StreamingHttpResponse,
)
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST
from django.views.generic import (
    CreateView,
    DeleteView,
    DetailView,
    ListView,
    TemplateView,
    UpdateView,
    View,
)

from .utils import (
    _r2,
    _ordering_maps,
    current_cycle as _current_cycle,
    eligible_student_ids_for_invoice,
    render_pdf as _render_pdf,
    _student_wallet,
    _invoice_cycle_key,
    _previous_balance_before,
    _previous_due_breakdown,
    _receipt_invoice_snapshot,
)

from .forms import (
    AdvanceReceiptForm,
    BudgetForm,
    DeductionFormSet,
    InvoiceForm,
    ReceiptForm,
    SchoolFeesForm,
    SalaryInvoiceForm,
    StudentUniformForm,
    UniformForm,
    UniformFormSet,
    UniformTypeForm,
)

from .services import InvoiceAllocator
from .models import (
    AdvanceReceipt,
    Budget,
    BudgetCategory,
    Invoice,
    Receipt,
    SalaryApproval,
    SalaryApprovalStatus,
    SalaryInvoice,
    SchoolFees,
    StudentAccount,
    StudentUniform,
    Uniform,
    UniformType,
)

try:
    from .models import WalletEntry  # type: ignore
except Exception:
    WalletEntry = None  # type: ignore

from apps.corecode.models import AcademicSession, AcademicTerm, Installment, StudentClass
from apps.staffs.models import Staff
from apps.students.models import Student, StudentTermAssignment

logger = logging.getLogger(__name__)

DECIMAL = DecimalField(max_digits=16, decimal_places=2)
DEC_ZERO = Value(Decimal("0.00"), output_field=DECIMAL)

BANKS: dict[str, dict[str, str]] = {
    "NMB": {"acct": "31706600290", "name": "VICTORY SKILLS AND TALENTS DEVELOPMENT AGENCY"},
    "CRDB": {"acct": "0150725750700", "name": "VICTORY PRIMARY SCHOOL"},
}




# ===========================================================================
# Helpers
# ===========================================================================
def _paginate(obj_list: Iterable, request: HttpRequest, per_page: int = 20):
    """
    Safe pagination for BOTH QuerySets and python lists.

    IMPORTANT FIX:
    - Django Paginator will call object_list.count() if present.
      Python lists have list.count(x) which breaks when called without args.
    """
    if isinstance(obj_list, QuerySet):
        paginator = Paginator(obj_list, per_page)
    else:
        paginator = Paginator(list(obj_list), per_page)
    return paginator.get_page(request.GET.get("page") or 1)


def _wants_json(request: HttpRequest) -> bool:
    fmt = (request.GET.get("format") or "").lower().strip()
    if fmt == "json":
        return True
    accept = request.headers.get("Accept", "")
    return "application/json" in accept or accept.strip() == "*/*"


def _parse_month(s: Optional[str]) -> Optional[datetime]:
    if not s:
        return None
    try:
        return datetime.strptime(s, "%Y-%m")
    except ValueError:
        return None


def _safe_pos(map_: dict[str, int], key: Any, default: int = 999999) -> int:
    """Safe position lookup (no KeyError)."""
    return map_.get(str(key), default)


def _invoice_expected(inv: Invoice) -> Decimal:
    """Expected amount for invoice using expected_amount() where available."""
    try:
        return Decimal(inv.expected_amount() or 0)
    except Exception:
        return Decimal(getattr(inv, "amount_payable", 0) or 0)


def _invoice_paid(inv: Invoice) -> Decimal:
    """Total paid on invoice from receipts."""
    try:
        return Decimal(inv.amount_paid() or 0)
    except Exception:
        return Decimal(inv.receipts.aggregate(t=Coalesce(Sum("amount_paid"), DEC_ZERO))["t"] or 0)


def _invoice_balance(inv: Invoice) -> Decimal:
    """Balance = expected - paid (can be negative)."""
    try:
        return Decimal(inv.balance() or 0)
    except Exception:
        return _r2(_invoice_expected(inv) - _invoice_paid(inv))


def _account_add_credit(account: StudentAccount, amount: Decimal) -> Decimal:
    amount = _r2(amount)
    if amount <= 0:
        return Decimal("0.00")
    if hasattr(account, "add_credit"):
        return _r2(account.add_credit(amount))  # type: ignore
    account.credit_balance = _r2((account.credit_balance or 0) + amount)
    account.save(update_fields=["credit_balance"])
    return amount


def _account_take_credit(account: StudentAccount, amount: Decimal) -> Decimal:
    amount = _r2(amount)
    if amount <= 0:
        return Decimal("0.00")
    if hasattr(account, "take_credit"):
        return _r2(account.take_credit(amount))  # type: ignore
    wallet = _r2(account.credit_balance or 0)
    used = min(wallet, amount)
    account.credit_balance = _r2(wallet - used)
    account.save(update_fields=["credit_balance"])
    return used


# ===========================================================================
# Dashboard / Landing
# ===========================================================================
class SelectLinkView(LoginRequiredMixin, PermissionRequiredMixin, TemplateView):
    permission_required = "finance.view_invoice"
    template_name = "finance/select_link.html"

    def get_context_data(self, **kw):
        ctx = super().get_context_data(**kw)
        try:
            ExpenseLine = apps.get_model("expenditures", "ExpenseLine")
            total_ops = ExpenseLine.objects.aggregate(t=Coalesce(Sum("total_cost"), DEC_ZERO))["t"]
        except Exception:
            total_ops = Decimal(0)

        ctx.update(
            total_invoices=Invoice.objects.count(),
            open_invoices=Invoice.objects.filter(is_closed=False).count(),
            salary_invoices_cnt=SalaryInvoice.objects.count(),
            advance_receipts=AdvanceReceipt.objects.count(),
            expenditures=_r2(total_ops),
        )
        return ctx


# ===========================================================================
# AJAX: eligible students & lookups (Invoice form)
# ===========================================================================
@require_GET
@login_required
def eligible_students(request: HttpRequest) -> JsonResponse:
    """
    Students eligible to be invoiced for (session, installment).

    Returns:
      {
        "results": [
          {
            "id": 12,
            "name": "Boaz Simon",
            "class": "Form 2A",
            "class_name": "Form 2A",
            "class_id": 4,
            "registration": "REG-0021",
            "credit": 15000.0,
          },
          ...
        ],
        "classes": [
          {"id": 4, "name": "Form 2A (14)", "raw_name": "Form 2A", "count": 14},
          ...
        ],
        "count": 14,
      }

    Rules:
    - current invoice's student is always included during edit
    - optional class_id narrows results only after eligibility is computed
    - wallet credit included for smarter frontend preview
    """
    sess = (request.GET.get("session_id") or "").strip()
    inst = (request.GET.get("installment_id") or "").strip()
    invoice_id = (request.GET.get("invoice_id") or "").strip()
    class_id = (request.GET.get("class_id") or "").strip()

    if not (sess and inst):
        return JsonResponse({"results": [], "classes": [], "count": 0})

    cur_term = AcademicTerm.objects.filter(current=True).first()
    term_id = getattr(cur_term, "id", None)

    eligible_ids: set[int] = set()

    # Primary source: utility helper if available
    if callable(eligible_student_ids_for_invoice):
        try:
            ids = eligible_student_ids_for_invoice(sess, inst, term_obj=cur_term)  # type: ignore
            eligible_ids = {int(x) for x in (ids or [])}
        except Exception:
            logger.exception("eligible_student_ids_for_invoice failed for session=%s installment=%s", sess, inst)

    # Fallback source: current term assignment - billed students within same cycle excluded
    if not eligible_ids and term_id:
        try:
            assign_qs = StudentTermAssignment.objects.filter(
                academic_session_id=sess,
                academic_term_id=term_id,
            )
            candidate_ids = set(assign_qs.values_list("student_id", flat=True))

            billed_qs = Invoice.objects.filter(session_id=sess, installment_id=inst)
            if invoice_id:
                billed_qs = billed_qs.exclude(pk=invoice_id)

            billed_ids = set(billed_qs.values_list("student_id", flat=True))
            eligible_ids = candidate_ids - billed_ids
        except Exception:
            logger.exception("Fallback eligibility resolution failed for session=%s installment=%s", sess, inst)
            eligible_ids = set()

    # Always include current invoice's student during update flow
    if invoice_id:
        try:
            inv = Invoice.objects.select_related("student").get(pk=invoice_id)
            if inv.student_id:
                eligible_ids.add(int(inv.student_id))
        except Invoice.DoesNotExist:
            pass
        except Exception:
            logger.exception("Failed adding current invoice student into eligible list for invoice=%s", invoice_id)

    if not eligible_ids:
        return JsonResponse({"results": [], "classes": [], "count": 0})

    # Active students only
    student_qs = (
        Student.objects.filter(id__in=eligible_ids)
        .select_related("current_class")
        .order_by("surname", "firstname")
    )
    try:
        student_qs = student_qs.filter(current_status="active", completed=False)
    except Exception:
        try:
            student_qs = student_qs.filter(is_active=True)
        except Exception:
            pass

    # Build class buckets BEFORE applying optional class filter
    class_rows = (
        student_qs.values("current_class_id", "current_class__name")
        .annotate(count=Count("id"))
        .order_by("current_class__name")
    )

    classes = []
    for row in class_rows:
        cid = row.get("current_class_id")
        if not cid:
            continue
        raw_name = row.get("current_class__name") or "No Class"
        cnt = int(row.get("count") or 0)
        classes.append(
            {
                "id": cid,
                "name": f"{raw_name} ({cnt})",
                "raw_name": raw_name,
                "count": cnt,
            }
        )

    if class_id:
        student_qs = student_qs.filter(current_class_id=class_id)

    wallet_map = {
        sid: _r2(credit or 0)
        for sid, credit in StudentAccount.objects.filter(student_id__in=student_qs.values_list("id", flat=True))
        .values_list("student_id", "credit_balance")
    }

    results = []
    for s in student_qs:
        full_name = f"{getattr(s, 'firstname', '')} {getattr(s, 'surname', '')}".strip() or str(s)
        cls_name = getattr(getattr(s, "current_class", None), "name", "") or ""
        results.append(
            {
                "id": s.id,
                "name": full_name,
                "class": cls_name,
                "class_name": cls_name,
                "class_id": s.current_class_id,
                "registration": getattr(s, "registration_number", "") or "",
                "credit": float(wallet_map.get(s.id, Decimal("0.00"))),
            }
        )

    return JsonResponse(
        {
            "results": results,
            "classes": classes,
            "count": len(results),
        }
    )


@require_GET
@login_required
def school_fees_options(request: HttpRequest) -> JsonResponse:
    """
    Options for SchoolFees select when session changes.

    Returns:
      {
        "results": [
          {
            "id": 3,
            "text": "TUITION — 1,200,000 TZS",
            "category": "TUITION",
            "annual": 1200000.0,
            "installment": 400000.0,
          }
        ]
      }
    """
    sess = (request.GET.get("session_id") or "").strip()
    if not sess:
        return JsonResponse({"results": []})

    qs = (
        SchoolFees.objects.filter(session_id=sess)
        .select_related("session")
        .order_by(Lower("category"), "id")
    )

    results = []
    for sf in qs:
        try:
            inst_amt = sf.installment_amount()
        except Exception:
            inst_amt = 0

        annual = _r2(getattr(sf, "annual_amount", 0))
        results.append(
            {
                "id": sf.id,
                "text": f"{sf.category} — {annual:,.0f} TZS",
                "category": sf.category,
                "annual": float(annual),
                "installment": float(_r2(inst_amt)),
            }
        )

    return JsonResponse({"results": results})


@require_GET
@login_required
def last_school_fees(request: HttpRequest) -> JsonResponse:
    """
    Return most recently used SchoolFees for given student + session.

    Smarter than plain created_at:
    - prefers the latest invoice in natural session/installment order
    - falls back to created_at/id ordering
    """
    sid = (request.GET.get("student_id") or "").strip()
    sess = (request.GET.get("session_id") or "").strip()

    if not (sid and sess):
        return JsonResponse({"error": "Missing parameters"}, status=400)

    try:
        invoices = list(
            Invoice.objects.filter(student_id=sid, session_id=sess)
            .exclude(school_fees__isnull=True)
            .select_related("school_fees", "installment", "session")
        )
    except Exception:
        invoices = []

    if not invoices:
        return JsonResponse({"id": None, "category": None})

    try:
        _, _, sess_pos, inst_pos = _ordering_maps()
        invoices.sort(
            key=lambda inv: (
                _safe_pos(sess_pos, getattr(inv, "session_id", None)),
                _safe_pos(inst_pos, getattr(inv, "installment_id", None)),
                getattr(inv, "created_at", timezone.now()),
                getattr(inv, "id", 0),
            ),
            reverse=True,
        )
    except Exception:
        invoices.sort(
            key=lambda inv: (
                getattr(inv, "created_at", timezone.now()),
                getattr(inv, "id", 0),
            ),
            reverse=True,
        )

    inv = invoices[0]
    if not inv.school_fees_id:
        return JsonResponse({"id": None, "category": None})

    sf = inv.school_fees
    try:
        inst_amt = sf.installment_amount()
    except Exception:
        inst_amt = 0

    return JsonResponse(
        {
            "id": inv.school_fees_id,
            "category": sf.category,
            "annual": float(_r2(getattr(sf, "annual_amount", 0))),
            "installment": float(_r2(inst_amt)),
        }
    )


# ===========================================================================
# Budgets# ===========================================================================
# Budgets
# ===========================================================================
@dataclass
class BudgetUsageParts:
    salaries: Decimal = Decimal("0.00")
    expenses: Decimal = Decimal("0.00")
    seasonal_purchases: Decimal = Decimal("0.00")
    kitchen_purchases: Decimal = Decimal("0.00")
    processing_fees: Decimal = Decimal("0.00")

    @property
    def operations(self) -> Decimal:
        return (
            (self.expenses or 0)
            + (self.seasonal_purchases or 0)
            + (self.kitchen_purchases or 0)
            + (self.processing_fees or 0)
        )

    @property
    def total(self) -> Decimal:
        return (self.salaries or 0) + self.operations


class BudgetUsageCalculator:
    @staticmethod
    def for_budget(budget: Budget) -> BudgetUsageParts:
        """
        Prefer model's usage_parts(); tolerate partial returns.
        Fallback: salaries-only if expenditures app isn't wired.
        """
        try:
            raw = budget.usage_parts()
            if isinstance(raw, dict):
                return BudgetUsageParts(
                    salaries=Decimal(raw.get("salaries", 0) or 0),
                    expenses=Decimal(raw.get("expenses", raw.get("ops", 0)) or 0),
                    seasonal_purchases=Decimal(raw.get("seasonal_purchases", raw.get("seasonal", 0)) or 0),
                    kitchen_purchases=Decimal(raw.get("kitchen_purchases", raw.get("kitchen", 0)) or 0),
                    processing_fees=Decimal(raw.get("processing_fees", 0) or 0),
                )
            return BudgetUsageParts(
                salaries=Decimal(getattr(raw, "salaries", 0) or 0),
                expenses=Decimal(getattr(raw, "expenses", getattr(raw, "ops", 0)) or 0),
                seasonal_purchases=Decimal(getattr(raw, "seasonal_purchases", getattr(raw, "seasonal", 0)) or 0),
                kitchen_purchases=Decimal(getattr(raw, "kitchen_purchases", getattr(raw, "kitchen", 0)) or 0),
                processing_fees=Decimal(getattr(raw, "processing_fees", 0) or 0),
            )
        except Exception:
            sal = budget.salary_invoices.aggregate(
                t=Coalesce(Sum("net_salary", output_field=DECIMAL), DEC_ZERO)
            )["t"] or Decimal(0)
            return BudgetUsageParts(salaries=_r2(sal))


class BudgetDashboardView(LoginRequiredMixin, PermissionRequiredMixin, TemplateView):
    template_name = "finance/budget/budget_dashboard.html"
    permission_required = "finance.view_budget"

    def get_context_data(self, **kw):  # noqa: C901
        ctx = super().get_context_data(**kw)
        g = self.request.GET
        sess = g.get("session")
        cat = g.get("category")

        qs = Budget.objects.select_related("session").order_by("-created_at")
        if sess:
            qs = qs.filter(session_id=sess)
        if cat:
            qs = qs.filter(category=cat)

        labels: List[str] = []
        alloc_series: List[Decimal] = []
        used_series: List[Decimal] = []
        rem_series: List[Decimal] = []
        by_cat_alloc: dict[str, Decimal] = defaultdict(Decimal)
        rows: List[dict[str, Any]] = []

        for b in qs:
            alloc = _r2(b.allocated_amount or 0)
            usage = BudgetUsageCalculator.for_budget(b)
            used = _r2(usage.total)
            remain = _r2(alloc - used)

            labels.append(b.name)
            alloc_series.append(alloc)
            used_series.append(used)
            rem_series.append(remain)
            by_cat_alloc[b.category] += alloc

            rows.append(
                dict(
                    obj=b,
                    alloc=alloc,
                    used=used,
                    remain=remain,
                    salaries=_r2(usage.salaries),
                    operations=_r2(usage.operations),
                    parts=dict(
                        salaries=_r2(usage.salaries),
                        ops=_r2(usage.expenses),
                        seasonal=_r2(usage.seasonal_purchases),
                        kitchen=_r2(usage.kitchen_purchases),
                        processing_fees=_r2(usage.processing_fees),
                    ),
                )
            )

        total_alloc = _r2(sum(alloc_series, Decimal(0)))
        total_used = _r2(sum(used_series, Decimal(0)))
        total_remain = _r2(total_alloc - total_used)

        # line-series: cumulative used % (safe)
        if total_alloc:
            cum = Decimal(0)
            line_series: List[float] = []
            for u in used_series:
                cum += u
                line_series.append(float((cum / total_alloc) * 100))
        else:
            line_series = [0 for _ in used_series]

        ctx.update(
            budgets=rows,
            total_alloc=total_alloc,
            total_used=total_used,
            total_remain=total_remain,
            labels=labels,
            alloc_series=[float(a) for a in alloc_series],
            used_series=[float(u) for u in used_series],
            rem_series=[float(r) for r in rem_series],
            line_labels=labels,
            line_series=line_series,
            pie_labels=[BudgetCategory(c).label for c in by_cat_alloc],
            pie_series=[float(v) for v in by_cat_alloc.values()],
            filters={"session": sess or "", "category": cat or ""},
            sessions=AcademicSession.objects.all(),
            now=timezone.now(),
        )
        return ctx


class BudgetListView(LoginRequiredMixin, PermissionRequiredMixin, ListView):
    model = Budget
    permission_required = "finance.view_budget"
    template_name = "finance/budget/budget_list.html"
    ordering = ["-created_at"]
    paginate_by = 30

    def get_queryset(self):
        qs = super().get_queryset().select_related("session").order_by("-created_at")
        g = self.request.GET
        if s := g.get("session"):
            qs = qs.filter(session_id=s)
        if c := g.get("category"):
            qs = qs.filter(category=c)
        return qs

    def get_context_data(self, **kw):
        ctx = super().get_context_data(**kw)
        qs = ctx.get("object_list", [])

        rows = []
        total_alloc = Decimal(0)
        total_used = Decimal(0)

        for b in qs:
            alloc = _r2(getattr(b, "allocated_amount", 0))
            usage = BudgetUsageCalculator.for_budget(b)
            used = _r2(usage.total)
            remain = _r2(alloc - used)

            rows.append(
                dict(
                    obj=b,
                    alloc=alloc,
                    used=used,
                    remain=remain,
                    parts=dict(
                        salaries=_r2(getattr(usage, "salaries", 0)),
                        ops=_r2(getattr(usage, "expenses", 0)),
                        seasonal=_r2(getattr(usage, "seasonal_purchases", 0)),
                        kitchen=_r2(getattr(usage, "kitchen_purchases", 0)),
                        processing_fees=_r2(getattr(usage, "processing_fees", 0)),
                    ),
                )
            )
            total_alloc += alloc
            total_used += used

        ctx.update(
            budgets=rows,
            total_alloc=_r2(total_alloc),
            total_used=_r2(total_used),
            total_remain=_r2(total_alloc - total_used),
            sessions=AcademicSession.objects.all(),
        )
        return ctx


class _BudgetBase(LoginRequiredMixin, PermissionRequiredMixin):
    model = Budget
    form_class = BudgetForm
    template_name = "finance/budget/budget_form.html"
    success_url = reverse_lazy("budget-list")

    def form_valid(self, form):
        try:
            resp = super().form_valid(form)
            messages.success(self.request, "Budget saved.")
            return resp
        except ValidationError as exc:
            form.add_error(None, exc)
            return self.form_invalid(form)


class BudgetCreateView(_BudgetBase, CreateView):
    permission_required = "finance.add_budget"


class BudgetUpdateView(_BudgetBase, UpdateView):
    permission_required = "finance.change_budget"


class BudgetDeleteView(LoginRequiredMixin, PermissionRequiredMixin, DeleteView):
    model = Budget
    permission_required = "finance.delete_budget"
    template_name = "finance/budget/budget_confirm_delete.html"
    success_url = reverse_lazy("budget-list")

    def delete(self, req, *a, **kw):
        self.object = self.get_object()
        if getattr(self.object, "salary_invoices", None) and self.object.salary_invoices.exists():
            messages.error(req, "Cannot delete – salary invoices exist.")
            return redirect("budget-list")
        messages.success(req, "Budget removed.")
        return super().delete(req, *a, **kw)


# ===========================================================================
# School Fees CRUD
# ===========================================================================
class SchoolFeesListView(LoginRequiredMixin, PermissionRequiredMixin, ListView):
    model = SchoolFees
    permission_required = "finance.view_schoolfees"
    template_name = "finance/school_fees_list.html"
    ordering = ["session__name", "category"]

    def get_queryset(self):
        qs = super().get_queryset().select_related("session").order_by("session__name", Lower("category"))
        if s := self.request.GET.get("session"):
            qs = qs.filter(session_id=s)
        return qs

    def get_context_data(self, **kw):
        ctx = super().get_context_data(**kw)
        ctx["sessions"] = AcademicSession.objects.all()
        return ctx


class _SchoolFeesBase(LoginRequiredMixin, PermissionRequiredMixin):
    model = SchoolFees
    form_class = SchoolFeesForm
    template_name = "finance/school_fees_form.html"
    success_url = reverse_lazy("school-fees-list")

    def form_valid(self, form):
        try:
            resp = super().form_valid(form)
            messages.success(self.request, "School fees saved.")
            return resp
        except Exception as exc:
            form.add_error(None, str(exc))
            return self.form_invalid(form)


class SchoolFeesCreateView(_SchoolFeesBase, CreateView):
    permission_required = "finance.add_schoolfees"


class SchoolFeesUpdateView(_SchoolFeesBase, UpdateView):
    permission_required = "finance.change_schoolfees"


class SchoolFeesDeleteView(LoginRequiredMixin, PermissionRequiredMixin, DeleteView):
    model = SchoolFees
    permission_required = "finance.delete_schoolfees"
    template_name = "finance/school_fees_confirm_delete.html"
    success_url = reverse_lazy("school-fees-list")

    def delete(self, req, *a, **kw):
        self.object = self.get_object()
        if getattr(self.object, "invoices", None) and self.object.invoices.exists():
            messages.error(req, "Cannot delete – invoices exist.")
            return redirect("school-fees-list")
        messages.success(req, "School-fees entry removed.")
        return super().delete(req, *a, **kw)


# ===========================================================================
# Salaries (payslips)
# ===========================================================================
class SalaryInvoiceDetailView(LoginRequiredMixin, PermissionRequiredMixin, DetailView):
    model = SalaryInvoice
    permission_required = "finance.view_salaryinvoice"
    template_name = "finance/salary_detail.html"

    def get_queryset(self):
        return super().get_queryset().select_related("staff", "budget").prefetch_related("deductions")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        s: SalaryInvoice = self.object
        ctx.update(
            deductions_list=s.deductions.all(),
            earning_lines=[
                ("Basic salary", s.basic_salary),
                ("Special allowance", s.special_allowance),
                ("Other allowance", s.allowance),
            ],
            statutory_lines=[
                ("NSSF (10%)", s.nssf_amount),
                ("WCF (0%)", getattr(s, "wcf_amount", 0)),
                ("PAYE", s.paye_amount),
                ("HELSB", s.helsb_amount),
            ],
            allow_print=self.request.GET.get("print") == "1",
            logo_url="/static/img/logo.jpg",
        )
        return ctx


class SalaryInvoiceListView(LoginRequiredMixin, PermissionRequiredMixin, ListView):
    model = SalaryInvoice
    permission_required = "finance.view_salaryinvoice"
    template_name = "finance/salary_list.html"
    paginate_by = 50
    ordering = ["-issued_date", "staff__surname"]

    @staticmethod
    def _parse_month_local(s: Optional[str]):
        try:
            return datetime.strptime(s, "%Y-%m") if s else None
        except ValueError:
            return None

    def get_queryset(self):
        qs = (
            super()
            .get_queryset()
            .select_related("staff", "budget")
            .prefetch_related("deductions")
            .annotate(extra_ded_total=Coalesce(Sum("deductions__amount"), Value(0, output_field=DecimalField())))
        )
        g = self.request.GET
        term = (g.get("q") or "").strip()
        m_from = self._parse_month_local(g.get("from"))
        m_to = self._parse_month_local(g.get("to"))

        if term:
            qs = qs.filter(
                Q(staff__firstname__icontains=term)
                | Q(staff__surname__icontains=term)
                | Q(staff__staff_id__icontains=term)
            )

        if m_from and m_to and m_to < m_from:
            m_from, m_to = m_to, m_from

        if m_from and m_to:
            last = (m_to + timedelta(days=32)).replace(day=1) - timedelta(days=1)
            qs = qs.filter(issued_date__range=[m_from.date(), last.date()])
        elif m_from:
            qs = qs.filter(issued_date__year=m_from.year, issued_date__month=m_from.month)
        return qs

    def get_context_data(self, **kw):
        ctx = super().get_context_data(**kw)
        g = self.request.GET
        qs = self.get_queryset()

        alloc = Budget.objects.aggregate(t=Coalesce(Sum("allocated_amount"), DEC_ZERO))["t"]
        used = qs.aggregate(t=Coalesce(Sum("net_salary"), DEC_ZERO))["t"]
        remain = (alloc or Decimal(0)) - (used or Decimal(0))

        ctx.update(
            budget_total_allocated=_r2(alloc),
            budget_total_used=_r2(used),
            budget_total_remaining=_r2(remain),
            budget_profit_loss=_r2(remain),
            budget_profit_loss_pct=_r2((remain / alloc * 100) if alloc else 0),
            q=g.get("q", ""),
            from_m=g.get("from", ""),
            to_m=g.get("to", ""),
        )

        buckets = defaultdict(lambda: {"invoices": [], "gross_tot": Decimal(0), "net_tot": Decimal(0)})
        for inv in qs.order_by("-month"):
            if not inv.month:
                continue
            key = inv.month.strftime("%Y-%m")
            b = buckets[key]
            b["invoices"].append(inv)
            b["gross_tot"] += Decimal(inv.gross_salary or 0)
            b["net_tot"] += Decimal(inv.net_salary or 0)
            b["month"] = inv.month

        ctx["buckets"] = [
            {
                "month": b["month"],
                "invoices": b["invoices"],
                "gross_tot": _r2(b["gross_tot"]),
                "net_tot": _r2(b["net_tot"]),
            }
            for b in sorted(buckets.values(), key=lambda x: x["month"], reverse=True)
        ]

        bar_labels, bar_gross, bar_net = [], [], []
        for b in ctx["buckets"][::-1]:
            bar_labels.append(b["month"].strftime("%b"))
            bar_gross.append(float(b["gross_tot"]))
            bar_net.append(float(b["net_tot"]))
        ctx.update(bar_labels=bar_labels, bar_gross=bar_gross, bar_net=bar_net)
        return ctx


class _SalaryInvoiceMixin(LoginRequiredMixin, PermissionRequiredMixin):
    model = SalaryInvoice
    form_class = SalaryInvoiceForm
    template_name = "finance/salary_form.html"
    success_url = reverse_lazy("salary-invoice-list")

    def _get_context(self, **extra):
        if not hasattr(self, "object"):
            self.object = None
        fs = DeductionFormSet(self.request.POST or None, instance=self.object, prefix="deduction")
        ctx = dict(form=extra.get("form", self.get_form()), deduction_formset=extra.get("deduction_formset", fs))
        return self.get_context_data(**ctx)

    def _handle_post(self):
        form = self.get_form()
        formset = DeductionFormSet(self.request.POST, instance=self.object, prefix="deduction")
        if not (form.is_valid() and formset.is_valid()):
            return self.render_to_response(self._get_context(form=form, deduction_formset=formset))

        with transaction.atomic():
            self.object = form.save()
            formset.instance = self.object
            formset.save()
            if hasattr(self.object, "recalc_from_deductions"):
                try:
                    self.object.recalc_from_deductions()
                except Exception:
                    pass

        messages.success(self.request, "Salary invoice saved.")
        return redirect(self.success_url)


class SalaryInvoiceCreateView(_SalaryInvoiceMixin, CreateView):
    permission_required = "finance.add_salaryinvoice"

    def get(self, *a, **kw):
        return self.render_to_response(self._get_context())

    def post(self, request, *a, **kw):
        self.object = None
        return self._handle_post()


class SalaryInvoiceUpdateView(_SalaryInvoiceMixin, UpdateView):
    permission_required = "finance.change_salaryinvoice"

    def get(self, request, *a, **kw):
        self.object = self.get_object()
        return self.render_to_response(self._get_context())

    def post(self, request, *a, **kw):
        self.object = self.get_object()
        return self._handle_post()


class SalaryInvoiceDeleteView(LoginRequiredMixin, PermissionRequiredMixin, DeleteView):
    model = SalaryInvoice
    permission_required = "finance.delete_salaryinvoice"
    template_name = "finance/salary_confirm_delete.html"
    success_url = reverse_lazy("salary-invoice-list")


@login_required
def staff_defaults(request: HttpRequest, pk: int) -> JsonResponse:
    s = get_object_or_404(Staff, pk=pk)
    return JsonResponse(
        {
            "basic_salary": str(s.salary or 0),
            "special_allowance": str(s.special_allowance or 0),
            "has_helsb": bool(s.has_helsb),
            "helsb_rate": float(s.helsb_rate_as_decimal or 0),
            "staff_id": s.staff_id or "",
            "staff_name": str(s),
            "job_title": getattr(s, "job_title", "") or "",
            "department": getattr(s, "department", "") or "",
            "bank_name": getattr(s, "bank_name", "") or "",
            "bank_account_number": getattr(s, "bank_account_number", "") or "",
            "bank_branch": getattr(s, "bank_branch", "") or "",
        }
    )

@login_required
def print_pdf(request: HttpRequest) -> HttpResponse:
    qs = SalaryInvoice.objects.all()
    if month := request.GET.get("month"):
        try:
            dt = datetime.strptime(month, "%Y-%m")
            qs = qs.filter(month__year=dt.year, month__month=dt.month)
        except ValueError:
            pass
    pdf = _render_pdf("finance/salary_pdf_template.html", {"invoices": qs})
    if not pdf:
        return HttpResponse("PDF generation failed.", status=500)
    return HttpResponse(pdf, content_type="application/pdf")


@login_required
def save_pdf(request: HttpRequest) -> HttpResponse:
    pdf = _render_pdf("finance/salary_pdf_template.html", {"invoices": SalaryInvoice.objects.all()})
    if not pdf:
        return HttpResponse("PDF generation failed.", status=500)
    resp = HttpResponse(pdf, content_type="application/pdf")
    resp["Content-Disposition"] = "attachment; filename=salary_invoices.pdf"
    return resp


# ===========================================================================
# Salary Approvals
# ===========================================================================
def _is_admin(user) -> bool:
    try:
        return bool(
            getattr(user, "is_superuser", False)
            or getattr(user, "is_staff", False)
            or user.has_perm("finance.change_salaryapproval")
        )
    except Exception:
        return False


def _staff_full(staff) -> str:
    p1 = (getattr(staff, "firstname", None) or "").strip()
    p2 = (getattr(staff, "middle_name", None) or "").strip()
    p3 = (getattr(staff, "surname", None) or "").strip()
    return " ".join([x for x in (p1, p2, p3) if x]).strip() or str(staff)


def _staff_initials(staff) -> str:
    f = (getattr(staff, "firstname", None) or " ").strip()[:1] or "?"
    l = (getattr(staff, "surname", None) or " ").strip()[:1] or "?"
    return (f + l).upper()


def _staff_code(staff) -> str:
    return (getattr(staff, "staff_id", None) or "").strip()


def _staff_search_q(term: str) -> Q:
    term = (term or "").strip()
    if not term:
        return Q()
    return (
        Q(staff__firstname__icontains=term)
        | Q(staff__middle_name__icontains=term)
        | Q(staff__surname__icontains=term)
        | Q(staff__staff_id__icontains=term)
        | Q(staff__job_title__icontains=term)
        | Q(staff__department__icontains=term)
    )


STATUS_BY_LABEL = {
    "P": SalaryApprovalStatus.PENDING,
    "A": SalaryApprovalStatus.APPROVED,
    "R": SalaryApprovalStatus.REJECTED,
    "PENDING": SalaryApprovalStatus.PENDING,
    "APPROVED": SalaryApprovalStatus.APPROVED,
    "REJECTED": SalaryApprovalStatus.REJECTED,
}


def _short_status(s: str) -> str:
    s = (s or "").upper()
    if s in ("P", "PENDING"):
        return "P"
    if s in ("A", "APPROVED"):
        return "A"
    return "R"


@dataclass
class ApprovalRow:
    pk: Optional[int]
    status: str  # 'P'|'A'|'R'
    role_hint: str
    comment: str
    decided_at: Optional[datetime]
    created_at: Optional[datetime]
    approver: Any
    invoice: SalaryInvoice
    staff_full: str
    staff_initials: str
    staff_code: str
    user_can_act: bool


class SalaryApprovalListView(LoginRequiredMixin, PermissionRequiredMixin, View):
    """
    IMPORTANT FIX:
    - This view returns a *python list* of rows (not a QuerySet).
    - Using Django ListView/Paginator directly would crash because list.count(x) exists.
    - We therefore paginate using our safe _paginate() helper.
    """
    permission_required = "finance.view_salaryapproval"
    template_name = "finance/salary_approvals/list.html"
    paginate_by = 100

    def _build_rows(self, request: HttpRequest) -> List[ApprovalRow]:
        user = request.user
        is_admin = _is_admin(user)

        dt = _parse_month(request.GET.get("month"))
        term = (request.GET.get("q") or "").strip()
        status_in = (request.GET.get("status") or "").upper().strip()
        approver_in = (request.GET.get("approver") or "").strip()

        inv_qs = SalaryInvoice.objects.select_related("staff", "budget").order_by("-month", "-id")
        if dt:
            inv_qs = inv_qs.filter(month__year=dt.year, month__month=dt.month)
        if term:
            inv_qs = inv_qs.filter(_staff_search_q(term))

        if not is_admin:
            my_inv_ids = SalaryApproval.objects.filter(approver=user).values_list("invoice_id", flat=True)
            inv_qs = inv_qs.filter(id__in=my_inv_ids)

        if is_admin and (approver_in or status_in in STATUS_BY_LABEL):
            ap = SalaryApproval.objects.all()
            if approver_in:
                if approver_in == "me":
                    ap = ap.filter(approver=user)
                elif approver_in.isdigit():
                    ap = ap.filter(approver_id=int(approver_in))
                elif approver_in.startswith("@"):
                    ap = ap.filter(approver__username__icontains=approver_in[1:])
                else:
                    ap = ap.filter(approver__username__icontains=approver_in)
            if status_in in STATUS_BY_LABEL:
                ap = ap.filter(status=STATUS_BY_LABEL[status_in])
            inv_qs = inv_qs.filter(id__in=ap.values_list("invoice_id", flat=True))

        invoices = list(inv_qs)
        inv_ids = [i.id for i in invoices]

        ap_map: Dict[int, SalaryApproval] = {}
        if inv_ids:
            ap_qs = (
                SalaryApproval.objects.filter(invoice_id__in=inv_ids)
                .select_related("approver")
                .order_by("invoice_id", "-created_at", "-id")
            )
            for a in ap_qs:
                ap_map.setdefault(a.invoice_id, a)

        rows: List[ApprovalRow] = []
        for inv in invoices:
            ap = ap_map.get(inv.id)
            status = _short_status(ap.status) if ap else "P"
            can_act = bool(ap and ap.status == SalaryApprovalStatus.PENDING and (is_admin or ap.approver_id == user.id))
            rows.append(
                ApprovalRow(
                    pk=(ap.pk if ap else None),
                    status=status,
                    role_hint=(ap.role_hint if ap else ""),
                    comment=(ap.comment if ap else ""),
                    decided_at=(ap.decided_at if ap else None),
                    created_at=(ap.created_at if ap else None),
                    approver=(ap.approver if ap else None),
                    invoice=inv,
                    staff_full=_staff_full(inv.staff),
                    staff_initials=_staff_initials(inv.staff),
                    staff_code=_staff_code(inv.staff),
                    user_can_act=can_act,
                )
            )
        return rows

    def get(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        rows = self._build_rows(request)

        # counts from FULL result (not only page)
        pending = sum(1 for r in rows if r.status == "P")
        approved = sum(1 for r in rows if r.status == "A")
        rejected = sum(1 for r in rows if r.status == "R")

        # group summaries (full)
        buckets: Dict[Any, Dict[str, Any]] = {}
        for r in rows:
            if not getattr(r.invoice, "month", None):
                continue
            m = r.invoice.month.replace(day=1)
            g = buckets.setdefault(m, dict(month=m, items=[], pending=0, approved=0, rejected=0, total_net=Decimal(0)))
            g["items"].append(r)
            if r.status == "P":
                g["pending"] += 1
            elif r.status == "A":
                g["approved"] += 1
            elif r.status == "R":
                g["rejected"] += 1
            g["total_net"] += Decimal(r.invoice.net_salary or 0)

        groups = sorted(buckets.values(), key=lambda x: x["month"], reverse=True)

        page = _paginate(rows, request, self.paginate_by)

        if _wants_json(request):
            out = []
            for r in page.object_list:
                inv, usr = r.invoice, r.approver
                out.append(
                    {
                        "approval_id": r.pk,
                        "status": r.status,
                        "comment": r.comment or "",
                        "decided_at": r.decided_at.isoformat() if r.decided_at else None,
                        "created_at": r.created_at.isoformat() if r.created_at else None,
                        "can_act": r.user_can_act,
                        "approver": {
                            "id": getattr(usr, "id", None),
                            "username": getattr(usr, "username", None),
                            "name": (getattr(usr, "get_full_name", lambda: "")() or getattr(usr, "username", "")),
                        } if usr else None,
                        "staff": {
                            "full": r.staff_full,
                            "initials": r.staff_initials,
                            "code": r.staff_code,
                            "job_title": getattr(inv.staff, "job_title", ""),
                            "department": getattr(inv.staff, "department", ""),
                        },
                        "invoice": {
                            "id": inv.id,
                            "month": inv.month.isoformat() if inv.month else None,
                            "issued_date": inv.issued_date.isoformat() if getattr(inv, "issued_date", None) else None,
                            "gross_salary": str(inv.gross_salary),
                            "net_salary": str(inv.net_salary),
                            "paye_amount": str(inv.paye_amount),
                            "nssf_amount": str(inv.nssf_amount),
                            "wcf_amount": str(getattr(inv, "wcf_amount", 0)),
                            "helsb_amount": str(inv.helsb_amount),
                        },
                    }
                )

            group_summaries = [
                {
                    "month": g["month"].strftime("%Y-%m-01"),
                    "count": len(g["items"]),
                    "pending": g["pending"],
                    "approved": g["approved"],
                    "rejected": g["rejected"],
                    "total_net": str(g["total_net"]),
                }
                for g in groups
            ]
            return JsonResponse(
                {
                    "results": out,
                    "groups": group_summaries,
                    "count": len(rows),
                    "page": page.number,
                    "num_pages": page.paginator.num_pages,
                }
            )

        return render(
            request,
            self.template_name,
            {
                "approvals": page,
                "page_obj": page,
                "counts": {"pending": pending, "approved": approved, "rejected": rejected},
                "is_admin": _is_admin(request.user),
                "filters": {
                    "status": request.GET.get("status", ""),
                    "month": request.GET.get("month", ""),
                    "q": request.GET.get("q", ""),
                    "approver": request.GET.get("approver", ""),
                },
                "groups": groups,
            },
        )


class SalaryApprovalDetailView(LoginRequiredMixin, PermissionRequiredMixin, DetailView):
    model = SalaryApproval
    permission_required = "finance.view_salaryapproval"
    raise_exception = True
    template_name = "finance/salary_approvals/detail.html"
    context_object_name = "approval"

    def get_queryset(self):
        base = SalaryApproval.objects.select_related(
            "invoice", "invoice__staff", "invoice__budget", "approver"
        ).prefetch_related("invoice__deductions")
        return base if _is_admin(self.request.user) else base.filter(approver=self.request.user)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        a: SalaryApproval = self.object
        inv = a.invoice

        earnings = [
            ("Basic salary", inv.basic_salary),
            ("Special allowance", inv.special_allowance),
            ("Other allowance", inv.allowance),
        ]
        statutory = [
            ("NSSF (10%)", inv.nssf_amount),
            ("WCF (0%)", getattr(inv, "wcf_amount", 0)),
            ("PAYE", inv.paye_amount),
            ("HELSB", inv.helsb_amount),
        ]
        extras_qs = inv.deductions.all()
        ded_total = extras_qs.aggregate(t=Coalesce(Sum("amount"), DEC_ZERO))["t"] or Decimal("0.00")

        try:
            fp = inv.fingerprint()
        except Exception:
            fp = ""

        fp_mismatch = bool(getattr(a, "slip_fingerprint", "") and fp and a.slip_fingerprint != fp)

        is_admin = _is_admin(self.request.user)
        is_pending = a.status == SalaryApprovalStatus.PENDING
        can_act = is_pending and (is_admin or a.approver_id == self.request.user.id) and not fp_mismatch

        total_statutory = (
            (inv.nssf_amount or 0)
            + (getattr(inv, "wcf_amount", 0) or 0)
            + (inv.paye_amount or 0)
            + (inv.helsb_amount or 0)
        )
        total_deductions = total_statutory + (ded_total or 0)

        ctx.update(
            appr=a,
            invoice=inv,
            staff=inv.staff,
            earnings=earnings,
            statutory=statutory,
            deductions=list(extras_qs),
            ded_total=ded_total,
            total_statutory=total_statutory,
            total_deductions=total_deductions,
            can_act=can_act,
            fp_mismatch=fp_mismatch,
            is_admin=is_admin,
        )
        return ctx

    def render_to_response(self, context, **response_kwargs):
        if not _wants_json(self.request):
            return super().render_to_response(context, **response_kwargs)

        a: SalaryApproval = self.object
        inv = a.invoice
        extras = [{"id": d.id, "reason": d.reason, "amount": str(d.amount)} for d in inv.deductions.all()]
        payload = {
            "id": a.id,
            "status": a.status,
            "status_label": a.get_status_display(),
            "comment": a.comment or "",
            "decided_at": a.decided_at.isoformat() if a.decided_at else None,
            "created_at": a.created_at.isoformat(),
            "can_act": context.get("can_act", False),
            "fp_mismatch": context.get("fp_mismatch", False),
            "approver": getattr(a.approver, "username", None),
            "invoice": {
                "id": inv.id,
                "month": inv.month.isoformat() if inv.month else None,
                "issued_date": inv.issued_date.isoformat() if getattr(inv, "issued_date", None) else None,
                "staff": _staff_full(inv.staff),
                "gross_salary": str(inv.gross_salary),
                "paye_amount": str(inv.paye_amount),
                "nssf_amount": str(inv.nssf_amount),
                "wcf_amount": str(getattr(inv, "wcf_amount", 0)),
                "helsb_amount": str(inv.helsb_amount),
                "other_deductions_total": str(context.get("ded_total", Decimal("0.00"))),
                "statutory_total": str(context.get("total_statutory", Decimal("0.00"))),
                "total_deductions": str(context.get("total_deductions", Decimal("0.00"))),
                "net_salary": str(inv.net_salary),
                "deductions": extras,
            },
        }
        return JsonResponse(payload)


class SalaryApprovalActionView(LoginRequiredMixin, View):
    def post(self, request: HttpRequest, pk: int, *args, **kwargs) -> HttpResponse:
        action = (request.POST.get("action") or request.POST.get("decision") or "").lower().strip()
        comment = (request.POST.get("comment") or "").strip()

        with transaction.atomic():
            appr = SalaryApproval.objects.select_for_update().select_related("invoice", "approver").get(pk=pk)

            if not (_is_admin(request.user) or appr.approver_id == request.user.id):
                if _wants_json(request):
                    return JsonResponse({"ok": False, "error": "Forbidden"}, status=403)
                messages.error(request, "You are not allowed to act on this approval.")
                return redirect("salary-approval-detail", pk=pk)

            try:
                current_fp = appr.invoice.fingerprint()
            except Exception:
                current_fp = ""

            if getattr(appr, "slip_fingerprint", "") and current_fp and appr.slip_fingerprint != current_fp:
                appr.status = SalaryApprovalStatus.PENDING
                appr.decided_at = None
                appr.comment = (appr.comment or "")[:240]
                appr.slip_fingerprint = current_fp
                appr.save(update_fields=["status", "decided_at", "comment", "slip_fingerprint"])
                if _wants_json(request):
                    return JsonResponse({"ok": False, "error": "Slip changed; approval reset."}, status=409)
                messages.warning(request, "Slip changed. Approval reset to PENDING.")
                return redirect("salary-approval-detail", pk=pk)

            if appr.status in (SalaryApprovalStatus.APPROVED, SalaryApprovalStatus.REJECTED):
                msg = "Already decided."
                if _wants_json(request):
                    return JsonResponse({"ok": False, "message": msg, "status": appr.status}, status=409)
                messages.info(request, msg)
                return redirect("salary-approval-detail", pk=pk)

            if action == "approve":
                appr.status = SalaryApprovalStatus.APPROVED
            elif action == "reject":
                appr.status = SalaryApprovalStatus.REJECTED
            else:
                if _wants_json(request):
                    return JsonResponse({"ok": False, "error": "Invalid action"}, status=400)
                messages.error(request, "Invalid action.")
                return redirect("salary-approval-detail", pk=pk)

            appr.decided_at = timezone.now()
            if comment:
                appr.comment = ((appr.comment or "") + ("\n" if appr.comment else "") + comment)[:250]
            if not getattr(appr, "slip_fingerprint", "") and current_fp:
                appr.slip_fingerprint = current_fp
            appr.save(update_fields=["status", "decided_at", "comment", "slip_fingerprint"])

        if _wants_json(request):
            return JsonResponse({"ok": True, "status": appr.status, "decided_at": appr.decided_at.isoformat()})
        messages.success(request, f"Salary slip {action}d.")
        return redirect("salary-approval-detail", pk=pk)


class SalaryApprovalBulkActionView(LoginRequiredMixin, PermissionRequiredMixin, View):
    permission_required = "finance.change_salaryapproval"

    @transaction.atomic
    def post(self, request: HttpRequest, *a, **kw):
        action = (request.POST.get("action") or "").lower().strip()
        ids = request.POST.getlist("ids")
        comment = (request.POST.get("comment") or "").strip()

        if action not in {"approve", "reject"}:
            return JsonResponse({"ok": False, "error": "Invalid action"}, status=400)

        qs = SalaryApproval.objects.filter(pk__in=ids, status=SalaryApprovalStatus.PENDING)
        now = timezone.now()
        changed = 0

        for ap in qs.select_for_update().select_related("invoice"):
            try:
                current_fp = ap.invoice.fingerprint()
            except Exception:
                current_fp = ""

            if ap.slip_fingerprint and current_fp and ap.slip_fingerprint != current_fp:
                ap.status = SalaryApprovalStatus.PENDING
                ap.decided_at = None
                ap.slip_fingerprint = current_fp
                ap.save(update_fields=["status", "decided_at", "slip_fingerprint"])
                continue

            ap.status = SalaryApprovalStatus.APPROVED if action == "approve" else SalaryApprovalStatus.REJECTED
            ap.decided_at = now
            if comment:
                ap.comment = ((ap.comment or "") + ("\n" if ap.comment else "") + comment)[:250]
            if not ap.slip_fingerprint and current_fp:
                ap.slip_fingerprint = current_fp
            ap.save(update_fields=["status", "decided_at", "comment", "slip_fingerprint"])
            changed += 1

        if _wants_json(request):
            return JsonResponse({"ok": True, "changed": changed})
        messages.success(request, f"{changed} approval(s) {action}d.")
        return redirect("salary-approval-list")


@login_required
def salary_approval_stats(request: HttpRequest) -> HttpResponse:
    qs = SalaryApproval.objects.all() if _is_admin(request.user) else SalaryApproval.objects.filter(approver=request.user)
    data = qs.aggregate(
        pending=Count("id", filter=Q(status=SalaryApprovalStatus.PENDING)),
        approved=Count("id", filter=Q(status=SalaryApprovalStatus.APPROVED)),
        rejected=Count("id", filter=Q(status=SalaryApprovalStatus.REJECTED)),
    )
    return JsonResponse({k: int(v or 0) for k, v in data.items()})




from decimal import Decimal
from typing import Any
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, render
from django.contrib.auth.decorators import login_required
from django.utils import timezone


def _salary_slip_ctx(invoice: SalaryInvoice) -> dict[str, Any]:
    staff = invoice.staff
    deductions = list(invoice.deductions.all())
    ded_total = sum((Decimal(d.amount or 0) for d in deductions), Decimal("0.00"))

    earnings = [
        ("Basic salary", Decimal(invoice.basic_salary or 0)),
        ("Special allowance", Decimal(invoice.special_allowance or 0)),
        ("Other allowance", Decimal(invoice.allowance or 0)),
    ]

    statutory = [
        ("NSSF (10%)", Decimal(invoice.nssf_amount or 0)),
        ("WCF", Decimal(getattr(invoice, "wcf_amount", 0) or 0)),
        ("PAYE", Decimal(invoice.paye_amount or 0)),
        ("HELSB", Decimal(invoice.helsb_amount or 0)),
    ]

    total_earnings = sum((amt for _, amt in earnings), Decimal("0.00"))
    total_statutory = sum((amt for _, amt in statutory), Decimal("0.00"))
    total_deductions = total_statutory + ded_total

    full_name = " ".join(
        x for x in [
            (getattr(staff, "firstname", "") or "").strip(),
            (getattr(staff, "middle_name", "") or "").strip(),
            (getattr(staff, "surname", "") or "").strip(),
        ] if x
    ).strip() or str(staff)

    return {
        "invoice": invoice,
        "slip": invoice,
        "staff": staff,
        "staff_full_name": full_name,
        "deductions": deductions,
        "ded_total": _r2(ded_total),
        "earnings": [(label, _r2(amount)) for label, amount in earnings],
        "statutory": [(label, _r2(amount)) for label, amount in statutory],
        "total_earnings": _r2(total_earnings),
        "total_statutory": _r2(total_statutory),
        "total_deductions": _r2(total_deductions),
        "net_salary": _r2(invoice.net_salary or 0),
        "gross_salary": _r2(invoice.gross_salary or 0),
        "logo_url": "/static/img/logo.jpg",
        "allow_print": True,
        "generated_at": timezone.now(),

        # staff profile
        "staff_id": getattr(staff, "staff_id", "") or "",
        "job_title": getattr(staff, "job_title", "") or "",
        "department": getattr(staff, "department", "") or "",
        "bank_name": getattr(staff, "bank_name", "") or "",
        "bank_account_number": getattr(staff, "bank_account_number", "") or "",
        "bank_branch": getattr(staff, "bank_branch", "") or "",
        "tin_number": getattr(staff, "tin_number", "") or "",
        "nida_id": getattr(staff, "nida_id", "") or "",
    }



def salary_slip_view(request: HttpRequest, pk: int) -> HttpResponse:
    invoice = get_object_or_404(
        SalaryInvoice.objects.select_related("staff", "budget").prefetch_related("deductions"),
        pk=pk,
    )
    return render(request, "finance/salary_slip_print.html", _salary_slip_ctx(invoice))



def generate_salary_slip(request: HttpRequest, pk: int) -> HttpResponse:
    invoice = get_object_or_404(
        SalaryInvoice.objects.select_related("staff", "budget").prefetch_related("deductions"),
        pk=pk,
    )
    ctx = _salary_slip_ctx(invoice)
    pdf = _render_pdf("finance/salary_pdf_single.html", ctx)
    if not pdf:
        return HttpResponse("PDF generation failed.", status=500)

    staff_code = getattr(invoice.staff, "staff_id", "") or f"staff-{invoice.staff_id}"
    month_label = invoice.month.strftime("%Y-%m") if invoice.month else "salary-slip"

    response = HttpResponse(pdf, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="salary_slip_{staff_code}_{month_label}.pdf"'
    return response
    
    
# ===========================================================================
# Fees Invoices
# ===========================================================================
class _InvoiceFilters:
    def _base_qs(self):
        return (
            Invoice.objects
            .select_related("student", "session", "installment", "class_for", "school_fees")
            .prefetch_related("receipts")
        )

    def _filter(self, qs):
        g = self.request.GET
        term = (g.get("q") or "").strip()
        if term:
            qs = qs.filter(
                Q(student__firstname__icontains=term)
                | Q(student__surname__icontains=term)
                | Q(student__registration_number__icontains=term)
                | Q(invoice_number__icontains=term)
            )

        if cls := (g.get("class_filter") or "").strip():
            qs = qs.filter(class_for_id=cls)

        # ✅ DEFAULT SESSION: ikiwa user hajachagua session, tumia current session
        ses = (g.get("session") or "").strip()
        if not ses:
            cur_session, _, _ = _current_cycle()
            if cur_session:
                ses = str(cur_session.id)

        if ses:
            qs = qs.filter(session_id=ses)

        if cat := (g.get("fee_category") or "").strip():
            qs = qs.filter(school_fees__category__iexact=cat)

        if (g.get("status") or "").strip() == "open":
            qs = qs.filter(is_closed=False)

        return qs


class InvoiceListView(LoginRequiredMixin, PermissionRequiredMixin, View, _InvoiceFilters):
    """
    Student-fees summary:
    - Default shows CURRENT session only (current=True).
    - User can select older sessions from filter.
    - Pagination: 100 students per page.
    - Balance can be negative (credit).
    - Expected uses Invoice.expected_amount().
    - Receipts prefetched (O(1) per invoice).
    - CSV export streams rows.
    - KPI Balance Due = sum of positive balances only.
    """
    permission_required = "finance.view_invoice"
    template_name = "finance/invoice_list.html"
    paginate_by = 100  # ✅ 100 students per page

    def _summary_rows(self, qs):
        _, _, _, inst_pos = _ordering_maps()
        rows: "OrderedDict[int, dict[str, Any]]" = OrderedDict()

        for inv in qs:
            sid = inv.student_id
            row = rows.setdefault(
                sid,
                dict(
                    student=inv.student,
                    student_class=inv.class_for,
                    category=getattr(inv.school_fees, "category", ""),
                    latest_inst=inv.installment,
                    latest_invoice_id=inv.id,
                    total_expected=Decimal(0),
                    total_paid_cash=Decimal(0),
                    credit_applied=Decimal(0),
                    balance=Decimal(0),
                    overpaid=Decimal(0),
                ),
            )

            exp = Decimal(inv.expected_amount() or 0)
            row["total_expected"] += exp

            cash = sum(
                (Decimal(r.amount_paid) for r in inv.receipts.all() if r.payment_method != "CREDIT"),
                Decimal(0),
            )
            cred = sum(
                (Decimal(r.amount_paid) for r in inv.receipts.all() if r.payment_method == "CREDIT"),
                Decimal(0),
            )

            row["total_paid_cash"] += cash
            row["credit_applied"] += cred

            due = _r2(exp - (cash + cred))
            row["balance"] += due
            if due < 0:
                row["overpaid"] += (-due)

            if inv.installment and (
                row["latest_inst"] is None
                or _safe_pos(inst_pos, inv.installment_id, -1)
                > _safe_pos(inst_pos, getattr(row["latest_inst"], "id", None), -1)
            ):
                row["latest_inst"] = inv.installment
                row["latest_invoice_id"] = inv.id

            if inv.class_for:
                row["student_class"] = inv.class_for

        if rows:
            credits = {
                a.student_id: a.credit_balance
                for a in StudentAccount.objects.filter(student_id__in=rows.keys())
            }
            for sid, row in rows.items():
                row["unapplied_credit"] = credits.get(sid, Decimal(0))

        return list(rows.values())

    def _export_csv(self, rows):
        def header():
            return [
                "Student",
                "Class",
                "Category",
                "Latest Inst.",
                "Expected",
                "Paid (cash)",
                "Credit applied",
                "Unapplied credit",
                "Balance",
            ]

        def iter_rows():
            yield header()
            for r in rows:
                cls = r["student_class"].name if r["student_class"] else ""
                inst = r["latest_inst"].name if r["latest_inst"] else ""
                yield [
                    str(r["student"]),
                    cls,
                    str(r["category"]),
                    inst,
                    f"{_r2(r['total_expected'])}",
                    f"{_r2(r['total_paid_cash'])}",
                    f"{_r2(r['credit_applied'])}",
                    f"{_r2(r.get('unapplied_credit', Decimal(0)))}",
                    f"{_r2(r['balance'])}",
                ]

        buff = io.StringIO()
        writer = csv.writer(buff)

        def stream():
            for row in iter_rows():
                buff.seek(0)
                buff.truncate(0)
                writer.writerow(row)
                yield buff.getvalue()

        resp = StreamingHttpResponse(stream(), content_type="text/csv")
        resp["Content-Disposition"] = 'attachment; filename="student_invoice_summary.csv"'
        return resp

    def get(self, request: HttpRequest, *_, **__):
        # ✅ make sure we are always looking at a session (default current)
        cur_session, _, _ = _current_cycle()
        session_sel = (request.GET.get("session") or "").strip()
        if not session_sel and cur_session:
            session_sel = str(cur_session.id)

        qs = self._filter(self._base_qs()).order_by("student__surname", "installment__id")
        rows = self._summary_rows(qs)

        # ✅ KPIs should be for ALL filtered rows (not only current page)
        total_expected_all = _r2(sum((r["total_expected"] for r in rows), Decimal(0)))
        total_paid_all = _r2(sum((r["total_paid_cash"] for r in rows), Decimal(0)))
        total_credit_applied_all = _r2(sum((r["credit_applied"] for r in rows), Decimal(0)))
        total_unapplied_credit_all = _r2(sum((r.get("unapplied_credit", Decimal(0)) for r in rows), Decimal(0)))
        total_due_only_all = _r2(sum((r["balance"] for r in rows if r["balance"] > 0), Decimal(0)))
        total_overpaid_all = _r2(sum((-r["balance"] for r in rows if r["balance"] < 0), Decimal(0)))

        if request.GET.get("export") == "csv":
            return self._export_csv(rows)

        page = _paginate(rows, request, self.paginate_by)
        g = request.GET

        return render(
            request,
            self.template_name,
            {
                "students": page,
                "page_obj": page,

                "sessions": AcademicSession.objects.all(),
                "classes": StudentClass.objects.all(),
                "fee_categories": SchoolFees.objects.values_list("category", flat=True).distinct(),

                "q": g.get("q", ""),
                "class_filter": g.get("class_filter"),
                "session_sel": session_sel,  # ✅ dropdown will show current by default
                "fee_category": g.get("fee_category", ""),
                "total_expected": total_expected_all,
                "total_paid": total_paid_all,
                "total_credit": total_credit_applied_all,
                "total_ucredit": total_unapplied_credit_all,
                "total_balance": total_due_only_all,
                "total_overpaid": total_overpaid_all,
                "now": timezone.now(),
            },
        )

    def post(self, request: HttpRequest, *a, **kw):
        if request.POST.get("action") != "bulk_delete":
            return redirect("invoice-list")
        ids = request.POST.getlist("ids")
        qs = Invoice.objects.filter(id__in=ids, is_closed=False)
        deleted, _ = qs.delete()
        messages.success(request, f"Deleted {deleted} open invoice(s).")
        return HttpResponseRedirect(request.path)


class _InvoiceBase(LoginRequiredMixin, PermissionRequiredMixin):
    model = Invoice
    form_class = InvoiceForm
    template_name = "finance/invoice_form.html"
    success_url = reverse_lazy("invoice-list")
    raise_exception = True

    def get_form_kwargs(self):
        kw = super().get_form_kwargs()
        kw["request"] = self.request
        return kw

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        session, term, inst = _current_cycle()
        ctx.update(
            academic_term_id=getattr(term, "id", ""),
            current_session_id=getattr(session, "id", ""),
            current_installment_id=getattr(inst, "id", ""),
        )
        return ctx

    def form_invalid(self, form):
        messages.error(self.request, "Please fix the highlighted errors.")
        return super().form_invalid(form)

    @transaction.atomic
    def form_valid(self, form):
        try:
            self.object = form.save()
            messages.success(self.request, "Invoice saved.")
            return HttpResponseRedirect(self.get_success_url())
        except ValidationError as exc:
            form.add_error(None, getattr(exc, "message", str(exc)))
            return self.form_invalid(form)


class InvoiceCreateView(_InvoiceBase, CreateView):
    permission_required = "finance.add_invoice"


class InvoiceUpdateView(_InvoiceBase, UpdateView):
    permission_required = "finance.change_invoice"


class InvoiceDetailView(LoginRequiredMixin, PermissionRequiredMixin, DetailView):
    """
    Invoice detail (fixed wallet + previous-term logic):
    - Wallet = credit only (>= 0)  ✅
    - Previous term due = sum of unpaid (positive balances) ✅
    - Invoice 'balance' shown as due only (never negative) ✅
    - Overpay shown as info (credit_on_invoice) but NOT added to wallet to avoid double ✅
    """
    model = Invoice
    permission_required = "finance.view_invoice"
    template_name = "finance/invoice_detail.html"
    context_object_name = "invoice"

    def get_queryset(self):
        qs = (
            super()
            .get_queryset()
            .select_related("student", "class_for", "session", "installment", "school_fees")
        )

        prefetches = [Prefetch("receipts", queryset=Receipt.objects.order_by("-date_paid", "-id"))]

        # items prefetch (safe if related_name="items" exists)
        try:
            prefetches.append(Prefetch("items"))
        except Exception:
            pass

        return qs.prefetch_related(*prefetches)

    @staticmethod
    def _pos(x: Decimal) -> Decimal:
        return x if x > 0 else Decimal(0)

    def get_context_data(self, **kw):  # noqa: C901
        ctx = super().get_context_data(**kw)
        inv: Invoice = self.object

        # -------------------------
        # 1) CURRENT INVOICE SUMMARY
        # -------------------------
        exp_this = _invoice_expected(inv)
        paid_this = _r2(_invoice_paid(inv))
        bal_this = _r2(exp_this - paid_this)

        # - Due shown as positive only
        # - Credit_on_invoice is informational only (overpay on this invoice)
        due_this = _r2(self._pos(bal_this))                      # never negative
        credit_on_this = _r2(self._pos(Decimal(0) - bal_this))   # overpay

        # -------------------------
        # 2) ORDER MAPS
        # -------------------------
        _, _, _, inst_pos = _ordering_maps()
        cur_pos = _safe_pos(inst_pos, getattr(inv, "installment_id", None), 10_000)

        # -------------------------
        # 3) SESSION ROWS (same session)
        # -------------------------
        session_qs = (
            Invoice.objects.filter(student=inv.student, session=inv.session)
            .select_related("installment")
            .prefetch_related("receipts")
        )

        rows, tot_expected, tot_cash, tot_credit = [], Decimal(0), Decimal(0), Decimal(0)

        for i in session_qs:
            expected = _invoice_expected(i)

            cash = sum(
                (Decimal(r.amount_paid) for r in i.receipts.all() if r.payment_method != "CREDIT"),
                Decimal(0),
            )
            credit = sum(
                (Decimal(r.amount_paid) for r in i.receipts.all() if r.payment_method == "CREDIT"),
                Decimal(0),
            )

            balance = expected - (cash + credit)  # can be +due or -overpay
            rows.append(
                dict(
                    inst=i.installment,
                    invoice=i,
                    expected=_r2(expected),
                    paid_cash=_r2(cash),
                    credit_applied=_r2(credit),
                    balance=_r2(balance),
                    due=_r2(self._pos(balance)),                  # ✅ due only
                    overpay=_r2(self._pos(Decimal(0) - balance)),  # ✅ overpay only
                    status=(getattr(i, "status", "") or "").upper(),
                )
            )
            tot_expected += expected
            tot_cash += cash
            tot_credit += credit

        rows.sort(key=lambda r: _safe_pos(inst_pos, getattr(r["inst"], "id", None), 9999))

        session_paid = tot_cash + tot_credit
        session_balance = _r2(tot_expected - session_paid)

        # -------------------------
        # 4) PREVIOUS TERM DUE (IMPORTANT FIX)
        # -------------------------
        prev_inst_due = Decimal(0)
        for r in rows:
            pos = _safe_pos(inst_pos, getattr(r["inst"], "id", None), -1)
            if pos < cur_pos:
                prev_inst_due += Decimal(r["due"])  # ✅ only due

        prev_inst_due = _r2(prev_inst_due)

        other_qs = (
            Invoice.objects.filter(student=inv.student)
            .exclude(session=inv.session)
            .prefetch_related("receipts")
        )

        prev_sessions_due = Decimal(0)
        for i in other_qs:
            b = _invoice_expected(i) - _invoice_paid(i)
            if b > 0:
                prev_sessions_due += b

        prev_sessions_due = _r2(prev_sessions_due)
        previous_due = _r2(prev_inst_due + prev_sessions_due)

        total_due = _r2(previous_due + due_this)

        # -------------------------
        # 5) WALLET CREDIT (IMPORTANT FIX)
        # -------------------------
        raw_wallet = (
            StudentAccount.objects.filter(student=inv.student)
            .values_list("credit_balance", flat=True)
            .first()
            or Decimal(0)
        )
        raw_wallet = Decimal(raw_wallet)
        wallet_credit = _r2(self._pos(raw_wallet))  # ✅ clamp >=0

        # -------------------------
        # 6) NAV (prev/next)
        # -------------------------
        sib_ids = list(
            Invoice.objects.filter(student=inv.student)
            .order_by("session_id", "installment_id", "id")
            .values_list("id", flat=True)
        )
        prev_inv_id = next_inv_id = None
        try:
            idx = sib_ids.index(inv.id)
            prev_inv_id = sib_ids[idx - 1] if idx > 0 else None
            next_inv_id = sib_ids[idx + 1] if idx < len(sib_ids) - 1 else None
        except ValueError:
            pass

        pct_this = round((float(paid_this) / float(exp_this) * 100), 2) if exp_this else 0
        pct_session = round((float(session_paid) / float(tot_expected) * 100), 2) if tot_expected else 0

        try:
            items = list(inv.items.all())  # type: ignore
        except Exception:
            items = []

        ctx.update(
            receipts=list(inv.receipts.all()),  # already prefetched ordered
            items=items,
            expected=_r2(exp_this),
            total_paid=paid_this,

            balance=due_this,  # ✅ due only
            credit_on_invoice=credit_on_this,  # ✅ info only

            wallet_credit=wallet_credit,
            pct=pct_this,

            session_rows=rows,
            session_expected=_r2(tot_expected),
            session_paid_cash=_r2(tot_cash),
            session_credit_applied=_r2(tot_credit),
            session_balance=session_balance,
            session_pct=pct_session,

            previous_due=previous_due,
            previous_due_same_session=prev_inst_due,
            previous_due_other_sessions=prev_sessions_due,

            total_due=total_due,

            prev_inv_id=prev_inv_id,
            next_inv_id=next_inv_id,
        )
        return ctx


class InvoiceToggleStatusView(LoginRequiredMixin, PermissionRequiredMixin, View):
    permission_required = "finance.change_invoice"

    def post(self, request, pk):
        inv = get_object_or_404(Invoice, pk=pk)
        action = request.POST.get("action")

        if action == "close":
            if _invoice_balance(inv) <= 0:
                inv.status = "CLOSED"
                inv.is_closed = True
                inv.save(update_fields=["status", "is_closed"])
                messages.success(request, "Invoice marked as CLOSED.")
            else:
                messages.error(request, "Cannot close: balance still due.")
        elif action == "reopen":
            inv.status = "ACTIVE"
            inv.is_closed = False
            inv.save(update_fields=["status", "is_closed"])
            messages.success(request, "Invoice REOPENED.")
        return redirect("invoice-detail", pk=inv.pk)


class InvoiceInlineDeleteView(LoginRequiredMixin, PermissionRequiredMixin, View):
    permission_required = "finance.delete_invoice"

    def post(self, request, pk):
        inv = get_object_or_404(Invoice, pk=pk)
        pivot_pk = request.POST.get("pivot") or pk
        if inv.is_closed:
            messages.error(request, "Closed invoices can’t be deleted.")
            return redirect("invoice-detail", pk=pivot_pk)
        inv.delete()
        messages.success(request, "Invoice deleted.")
        if str(pivot_pk) == str(pk):
            return redirect("invoice-list")
        return redirect("invoice-detail", pk=pivot_pk)


class ReceiptInlineDeleteView(LoginRequiredMixin, PermissionRequiredMixin, View):
    permission_required = "finance.delete_receipt"

    def post(self, request, pk):
        r = get_object_or_404(Receipt, pk=pk)
        inv = r.invoice
        r.delete()
        messages.success(request, "Receipt deleted.")
        return redirect("invoice-detail", pk=inv.pk) if inv else redirect("invoice-list")


class InvoiceDeleteView(LoginRequiredMixin, PermissionRequiredMixin, DeleteView):
    model = Invoice
    permission_required = "finance.delete_invoice"
    template_name = "finance/invoice_confirm_delete.html"
    success_url = reverse_lazy("invoice-list")


# ===========================================================================
# APPLY WALLET CREDIT
# ===========================================================================
@login_required
@require_POST
@transaction.atomic
def invoice_apply_wallet(request: HttpRequest, pk: int):
    """
    Apply student wallet to THIS invoice only.

    IMPORTANT:
    - no manual account.take_credit() here
    - InvoiceAllocator / Receipt.save() own wallet mutation
    """
    inv = get_object_or_404(Invoice.objects.select_related("student"), pk=pk)

    need = _r2(_invoice_balance(inv))
    wallet = _student_wallet(inv.student)

    if need <= 0:
        return JsonResponse({"ok": False, "error": "Invoice tayari haina deni (balance <= 0)."}, status=400)
    if wallet <= 0:
        return JsonResponse({"ok": False, "error": "Wallet haina credit."}, status=400)

    allocator = InvoiceAllocator(inv.student)
    applied = _r2(
        allocator.apply_credit_to_invoice(
            invoice=inv,
            date=timezone.localdate(),
            comment="Wallet applied to invoice",
        )
    )

    if applied <= 0:
        return JsonResponse({"ok": False, "error": "Hakuna kiasi kilicho-apply."}, status=400)

    try:
        allocator.recompute_previous_balance_fields()
    except Exception:
        logger.exception("Failed to recompute previous-balance fields after wallet apply")

    inv.refresh_from_db()
    return JsonResponse(
        {
            "ok": True,
            "applied": float(applied),
            "new_balance": float(_r2(_invoice_balance(inv))),
            "wallet_left": float(_student_wallet(inv.student)),
        }
    )


# ===========================================================================
# Receipts & Advance receipts# ===========================================================================
# Receipts & Advance receipts
# ===========================================================================
class _ReceiptBase(LoginRequiredMixin, PermissionRequiredMixin):
    model = Receipt
    form_class = ReceiptForm
    template_name = "finance/receipt.html"
    success_url = reverse_lazy("invoice-list")
    permission_required = "finance.add_receipt"

    def get_form_kwargs(self):
        kw = super().get_form_kwargs()
        kw["invoice"] = getattr(self, "invoice", None)
        kw["request"] = self.request
        return kw


class AdvanceReceiptListView(LoginRequiredMixin, PermissionRequiredMixin, ListView):
    """
    List of advance / wallet credit top-ups.
    NOTE: Wallet truth is StudentAccount.credit_balance, AdvanceReceipt is audit/history.
    """
    model = AdvanceReceipt
    permission_required = "finance.view_advancereceipt"
    template_name = "finance/advance_receipt_list.html"
    paginate_by = 40
    ordering = ["-date_received", "-id"]

    def get_queryset(self):
        qs = (
            super()
            .get_queryset()
            .select_related("student", "received_by")
            .order_by("-date_received", "-id")
        )

        q = (self.request.GET.get("q") or "").strip()
        d1 = self.request.GET.get("from")
        d2 = self.request.GET.get("to")

        if q:
            qs = qs.filter(
                Q(student__firstname__icontains=q)
                | Q(student__surname__icontains=q)
                | Q(student__registration_number__icontains=q)
                | Q(transaction_ref__icontains=q)
            )

        def _parse(d):
            try:
                return datetime.strptime(d, "%Y-%m-%d").date() if d else None
            except ValueError:
                return None

        start, end = _parse(d1), _parse(d2)
        if start and end and end < start:
            start, end = end, start

        if start and end:
            qs = qs.filter(date_received__range=[start, end])
        elif start:
            qs = qs.filter(date_received__gte=start)
        elif end:
            qs = qs.filter(date_received__lte=end)

        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        qs = self.object_list
        total = qs.aggregate(t=Coalesce(Sum("amount_received"), DEC_ZERO))["t"] or Decimal(0)

        ctx.update(
            total=_r2(total),
            q=self.request.GET.get("q", ""),
            from_=self.request.GET.get("from", ""),
            to=self.request.GET.get("to", ""),
        )
        return ctx

    def render_to_response(self, context, **response_kwargs):
        if not _wants_json(self.request):
            return super().render_to_response(context, **response_kwargs)

        page = context.get("page_obj")
        rows = []
        for a in context["object_list"]:
            s = getattr(a, "student", None)
            rows.append(
                {
                    "id": a.id,
                    "student_id": getattr(s, "id", None),
                    "student": str(s) if s else None,
                    "registration": getattr(s, "registration_number", None),
                    "amount_received": str(a.amount_received),
                    "date_received": a.date_received.isoformat() if a.date_received else None,
                    "payment_method": getattr(a, "payment_method", ""),
                    "transaction_ref": getattr(a, "transaction_ref", ""),
                    "comment": getattr(a, "comment", ""),
                }
            )

        return JsonResponse(
            {
                "results": rows,
                "total": str(context.get("total", Decimal("0.00"))),
                "count": page.paginator.count if page else len(rows),
                "page": page.number if page else 1,
                "num_pages": page.paginator.num_pages if page else 1,
            }
        )


class ReceiptCreateView(_ReceiptBase, CreateView):
    """
    Advanced linked/general receipt entry.

    Behaviour
    ---------
    - If linked to a target invoice (?invoice=ID), any invoice can be paid
      (old or current cycle).
    - If cover_prev=True:
        previous debts -> current invoice -> later invoices
        using InvoiceAllocator.allocate_previous_then_current(...)
    - Otherwise:
        create one normal Receipt on the selected invoice, and let model logic
        handle overpayment -> wallet routing when applicable.
    - After successful mutation, refresh previous-balance fields for the student.
    """
    def dispatch(self, req, *a, **kw):
        inv_id = req.GET.get("invoice")
        self.invoice = get_object_or_404(
            Invoice.objects.select_related("student", "session", "installment"),
            pk=inv_id
        ) if inv_id else None
        return super().dispatch(req, *a, **kw)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)

        if getattr(self, "invoice", None):
            ctx.update(_receipt_invoice_snapshot(self.invoice))

        return ctx

    def get_success_url(self):
        target = getattr(self, "invoice", None) or getattr(self.object, "invoice", None)
        if target:
            return reverse("invoice-detail", kwargs={"pk": target.pk})
        return super().get_success_url()

    @transaction.atomic
    def form_valid(self, form):
        inv = self.invoice or form.cleaned_data.get("invoice")
        if not inv:
            form.add_error(None, "Missing invoice id.")
            return self.form_invalid(form)

        inv = Invoice.objects.select_for_update().select_related("student", "session", "installment").get(pk=inv.pk)

        amount = _r2(form.cleaned_data["amount_paid"])
        date_paid = form.cleaned_data["date_paid"]
        method = form.cleaned_data["payment_method"]
        tx_ref = form.cleaned_data.get("transaction_reference", "")
        note = form.cleaned_data.get("comment", "")
        cover_prev = bool(form.cleaned_data.get("cover_prev", False))
        staff = getattr(self.request.user, "staff", None)

        allocator = InvoiceAllocator(inv.student)

        before = _receipt_invoice_snapshot(inv)
        leftover = Decimal("0.00")
        self.object = None

        if cover_prev:
            leftover = _r2(
                allocator.allocate_previous_then_current(
                    amount,
                    current_invoice=inv,
                    date=date_paid,
                    payment_method=method,
                    transaction_reference=tx_ref,
                    comment=note or "Covers previous balance",
                    received_by=staff,
                )
            )
        else:
            bal_before = _r2(max(Decimal("0.00"), _invoice_balance(inv)))
            self.object = Receipt.objects.create(
                invoice=inv,
                amount_paid=amount,
                date_paid=date_paid,
                payment_method=method,
                transaction_reference=tx_ref,
                comment=note,
                received_by=staff,
            )
            leftover = _r2(max(Decimal("0.00"), amount - bal_before))

        try:
            allocator.recompute_previous_balance_fields()
        except Exception:
            logger.exception("Failed to recompute previous-balance fields after receipt create")

        try:
            inv.refresh_from_db()
        except Exception:
            pass

        after = _receipt_invoice_snapshot(inv)

        if _wants_json(self.request):
            payload = {
                "ok": True,
                "invoice_id": inv.pk,
                "receipt_id": getattr(self.object, "pk", None),
                "mode": "cover_prev" if cover_prev else "single",
                "amount_entered": float(_r2(amount)),
                "wallet_leftover": float(_r2(leftover)),
                "before": {
                    "expected": float(before["expected"]),
                    "paid": float(before["total_paid"]),
                    "balance": float(before["balance"]),
                    "previous_due": float(before["previous_due"]),
                    "total_due": float(before["total_due"]),
                },
                "after": {
                    "expected": float(after["expected"]),
                    "paid": float(after["total_paid"]),
                    "balance": float(after["balance"]),
                    "previous_due": float(after["previous_due"]),
                    "total_due": float(after["total_due"]),
                    "wallet_credit": float(after["wallet_credit"]),
                },
                "redirect_url": self.get_success_url(),
            }
            if leftover > 0:
                payload["message"] = f"Overpayment {leftover:.2f} recorded as student credit."
            else:
                payload["message"] = "Payment recorded."
            return JsonResponse(payload)

        if cover_prev:
            if leftover > 0:
                messages.success(
                    self.request,
                    f"Payment routed across arrears and current invoice. Overpayment {leftover:.2f} recorded as student credit.",
                )
            else:
                messages.success(self.request, "Payment routed across previous dues and current invoice successfully.")
        else:
            if leftover > 0:
                messages.info(self.request, f"Overpayment {leftover:.2f} recorded as student credit.")
            messages.success(self.request, "Payment recorded.")

        return redirect(self.get_success_url())


class ReceiptUpdateView(_ReceiptBase, UpdateView):
    permission_required = "finance.change_receipt"

    def get_form_kwargs(self):
        kw = super().get_form_kwargs()
        if getattr(self, "object", None) and getattr(self.object, "invoice", None):
            kw["invoice"] = self.object.invoice
        return kw

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        inv = getattr(self.object, "invoice", None)
        if inv:
            snap = _receipt_invoice_snapshot(inv)
            ctx.update(snap)
            ctx["max_payable"] = _r2(max(Decimal("0.00"), snap["balance"]))
        return ctx

    def get_success_url(self):
        inv = getattr(self.object, "invoice", None)
        if inv:
            return reverse("invoice-detail", kwargs={"pk": inv.pk})
        return super().get_success_url()

    @transaction.atomic
    def form_valid(self, form):
        resp = super().form_valid(form)

        inv = getattr(self.object, "invoice", None)
        if inv and getattr(inv, "student", None):
            try:
                InvoiceAllocator(inv.student).recompute_previous_balance_fields()
            except Exception:
                logger.exception("Failed to recompute previous-balance fields after receipt update")

        messages.success(self.request, "Receipt updated.")
        return resp


class ReceiptDeleteView(LoginRequiredMixin, PermissionRequiredMixin, DeleteView):
    model = Receipt
    template_name = "finance/receipt_confirm_delete.html"
    permission_required = "finance.delete_receipt"
    success_url = reverse_lazy("invoice-list")

    def get_success_url(self):
        inv = getattr(self.object, "invoice", None)
        if inv:
            return reverse("invoice-detail", kwargs={"pk": inv.pk})
        return super().get_success_url()

    @transaction.atomic
    def delete(self, request, *args, **kwargs):
        self.object = self.get_object()
        inv = getattr(self.object, "invoice", None)
        student = getattr(inv, "student", None) if inv else None

        response = super().delete(request, *args, **kwargs)

        if student:
            try:
                InvoiceAllocator(student).recompute_previous_balance_fields()
            except Exception:
                logger.exception("Failed to recompute previous-balance fields after receipt delete")

        messages.success(request, "Receipt deleted.")
        return response


class ReceiptReassignView(LoginRequiredMixin, PermissionRequiredMixin, View):
    permission_required = "finance.change_receipt"
    template_name = "finance/receipt_reassign.html"

    def _get_receipt(self, **kwargs) -> Receipt:
        rid = kwargs.get("pk") or kwargs.get("receipt_id") or kwargs.get("id")
        if not rid:
            raise Http404("Missing receipt id")
        return get_object_or_404(
            Receipt.objects.select_related("invoice", "invoice__student", "invoice__session", "invoice__installment"),
            pk=rid,
        )

    def _sorted_targets_for_student(self, student: Student):
        qs = Invoice.objects.filter(student=student).select_related("session", "installment", "class_for")
        targets = list(qs)
        targets.sort(key=lambda inv: (1 if inv.is_closed else 0, *_invoice_cycle_key(inv)))
        return targets

    def get(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        r = self._get_receipt(**kwargs)
        current_invoice = r.invoice
        student = current_invoice.student if current_invoice else None

        targets = self._sorted_targets_for_student(student) if student else []

        if _wants_json(request):
            return JsonResponse(
                {
                    "receipt": {
                        "id": r.id,
                        "receipt_number": getattr(r, "receipt_number", ""),
                        "amount_paid": str(r.amount_paid),
                        "date_paid": r.date_paid.isoformat() if r.date_paid else None,
                        "payment_method": r.payment_method,
                        "invoice_id": current_invoice.id if current_invoice else None,
                    },
                    "targets": [
                        {
                            "id": inv.id,
                            "invoice_number": inv.invoice_number,
                            "session": getattr(inv.session, "name", ""),
                            "installment": getattr(inv.installment, "name", ""),
                            "class_for": getattr(inv.class_for, "name", ""),
                            "is_closed": bool(inv.is_closed),
                            "balance": float(_r2(_invoice_balance(inv))),
                            "is_current_target": bool(current_invoice and inv.id == current_invoice.id),
                        }
                        for inv in targets
                    ],
                }
            )

        return render(
            request,
            self.template_name,
            {
                "receipt": r,
                "current_invoice": current_invoice,
                "student": student,
                "targets": targets,
            },
        )

    @transaction.atomic
    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        r = self._get_receipt(**kwargs)
        old_invoice = r.invoice

        if not old_invoice:
            if _wants_json(request):
                return JsonResponse({"ok": False, "error": "Receipt has no invoice"}, status=400)
            messages.error(request, "Receipt has no invoice.")
            return redirect("invoice-list")

        new_invoice_id = request.POST.get("invoice_id") or request.POST.get("new_invoice_id")
        if not new_invoice_id or not str(new_invoice_id).isdigit():
            if _wants_json(request):
                return JsonResponse({"ok": False, "error": "Missing invoice_id"}, status=400)
            messages.error(request, "Please select a target invoice.")
            return redirect(request.path)

        new_invoice = get_object_or_404(
            Invoice.objects.select_related("student", "session", "installment"),
            pk=int(new_invoice_id),
        )

        if new_invoice.student_id != old_invoice.student_id:
            if _wants_json(request):
                return JsonResponse({"ok": False, "error": "Target invoice must belong to the same student"}, status=400)
            messages.error(request, "Target invoice must belong to the same student.")
            return redirect(request.path)

        if new_invoice.pk == old_invoice.pk:
            if _wants_json(request):
                return JsonResponse({"ok": True, "message": "Receipt already belongs to this invoice."})
            messages.info(request, "Receipt already belongs to the selected invoice.")
            return redirect("invoice-detail", pk=new_invoice.pk)

        student = new_invoice.student

        r.invoice = new_invoice
        r.save()

        try:
            InvoiceAllocator(student).recompute_previous_balance_fields()
        except Exception:
            logger.exception("Failed to recompute previous-balance fields after receipt reassign")

        if _wants_json(request):
            return JsonResponse(
                {
                    "ok": True,
                    "receipt_id": r.id,
                    "old_invoice_id": old_invoice.id,
                    "new_invoice_id": new_invoice.id,
                    "redirect_url": reverse("invoice-detail", kwargs={"pk": new_invoice.pk}),
                }
            )

        messages.success(request, f"Receipt reassigned to invoice {new_invoice.invoice_number}.")
        return redirect("invoice-detail", pk=new_invoice.pk)


class ReceiptUnlinkView(LoginRequiredMixin, PermissionRequiredMixin, View):
    permission_required = "finance.change_receipt"
    template_name = "finance/receipt_unlink_confirm.html"

    def _get_receipt(self, **kwargs) -> Receipt:
        rid = kwargs.get("pk") or kwargs.get("receipt_id") or kwargs.get("id")
        if not rid:
            raise Http404("Missing receipt id")
        return get_object_or_404(Receipt.objects.select_related("invoice", "invoice__student"), pk=rid)

    def get(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        r = self._get_receipt(**kwargs)
        if _wants_json(request):
            return JsonResponse(
                {
                    "id": r.id,
                    "invoice_id": r.invoice_id,
                    "amount_paid": str(r.amount_paid),
                    "date_paid": r.date_paid.isoformat() if r.date_paid else None,
                    "payment_method": r.payment_method,
                    "transaction_reference": getattr(r, "transaction_reference", ""),
                }
            )
        return render(request, self.template_name, {"receipt": r})

    @transaction.atomic
    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        r = self._get_receipt(**kwargs)
        old_invoice_id = r.invoice_id
        old_invoice = r.invoice
        student = getattr(old_invoice, "student", None)

        if not old_invoice_id:
            if _wants_json(request):
                return JsonResponse({"ok": False, "error": "Receipt already unlinked"}, status=409)
            messages.info(request, "Receipt already unlinked.")
            return redirect("invoice-list")

        if r.payment_method == "CREDIT":
            if _wants_json(request):
                return JsonResponse({"ok": False, "error": "CREDIT receipts cannot be unlinked from invoices."}, status=400)
            messages.error(request, "CREDIT receipts cannot be unlinked from invoices.")
            return redirect("invoice-detail", pk=old_invoice_id)

        try:
            for adv in r.generated_advances.all():
                adv.delete()
        except Exception:
            pass

        r.invoice = None
        r.save()

        if student:
            try:
                InvoiceAllocator(student).recompute_previous_balance_fields()
            except Exception:
                logger.exception("Failed to recompute previous-balance fields after receipt unlink")

        if _wants_json(request):
            return JsonResponse(
                {
                    "ok": True,
                    "receipt_id": r.id,
                    "old_invoice_id": old_invoice_id,
                    "redirect_url": reverse("invoice-list"),
                }
            )

        messages.success(request, "Receipt unlinked from invoice.")
        return redirect("invoice-list")


class StudentReceiptCreateView(_ReceiptBase, CreateView):
    """
    Advanced bulk student payment across OPEN invoices (FIFO).

    Behaviour
    ---------
    - Loads all student's OPEN invoices in natural session/installment order.
    - Shows richer context:
        * wallet credit
        * total expected / total already paid / total open due
        * invoice rows sorted in full academic cycle order
    - Uses InvoiceAllocator.allocate_fifo(...)
    - Any leftover becomes wallet credit via service/model flow.
    - Recomputes balance_from_previous_install after save for consistency.
    - Supports JSON response for AJAX / future modern UI usage.
    """
    template_name = "finance/student_receipt.html"
    permission_required = "finance.add_receipt"

    def dispatch(self, req, *a, **kw):
        self.student = get_object_or_404(
            Student.objects.select_related("current_class"),
            pk=kw["student_id"],
        )

        qs = (
            Invoice.objects.filter(student=self.student, is_closed=False)
            .select_related("session", "installment", "class_for", "school_fees")
            .prefetch_related("receipts")
        )

        self.invoices = sorted(list(qs), key=_invoice_cycle_key)
        self.invoice = self.invoices[0] if self.invoices else None
        self.outstanding = _r2(sum((max(Decimal("0.00"), _invoice_balance(i)) for i in self.invoices), Decimal("0.00")))
        self.total_expected = _r2(sum((_invoice_expected(i) for i in self.invoices), Decimal("0.00")))

        paid_cash = Decimal("0.00")
        credit_applied = Decimal("0.00")
        for inv in self.invoices:
            for r in inv.receipts.all():
                if r.payment_method == "CREDIT":
                    credit_applied += Decimal(r.amount_paid or 0)
                else:
                    paid_cash += Decimal(r.amount_paid or 0)

        self.total_paid_cash = _r2(paid_cash)
        self.total_credit_applied = _r2(credit_applied)
        self.wallet_credit = _student_wallet(self.student)

        self.invoice_rows = []
        for inv in self.invoices:
            bal = _r2(_invoice_balance(inv))
            self.invoice_rows.append(
                {
                    "invoice": inv,
                    "expected": _r2(_invoice_expected(inv)),
                    "paid": _r2(_invoice_paid(inv)),
                    "balance": bal,
                    "is_due": bal > 0,
                }
            )

        return super().dispatch(req, *a, **kw)

    def get_context_data(self, **kw):
        ctx = super().get_context_data(**kw)
        ctx.update(
            student=self.student,
            invoices=self.invoices,
            invoice_rows=self.invoice_rows,
            max_payable=_r2(self.outstanding),
            total_expected=self.total_expected,
            total_paid_cash=self.total_paid_cash,
            total_credit_applied=self.total_credit_applied,
            wallet_credit=self.wallet_credit,
            open_invoice_count=len(self.invoices),
            current_class=getattr(self.student, "current_class", None),
        )
        return ctx

    def get_success_url(self):
        return reverse("invoice-list")

    @transaction.atomic
    def form_valid(self, form):
        if not self.invoices:
            form.add_error(None, "This student has no open invoices. Use Wallet Top-up instead.")
            return self.form_invalid(form)

        amount = _r2(form.cleaned_data["amount_paid"])
        date_paid = form.cleaned_data["date_paid"]
        method = form.cleaned_data["payment_method"]
        tx_ref = form.cleaned_data.get("transaction_reference", "")
        note = form.cleaned_data.get("comment", "")
        staff = getattr(self.request.user, "staff", None)

        allocator = InvoiceAllocator(self.student)

        before_outstanding = _r2(self.outstanding)
        before_wallet = _student_wallet(self.student)

        leftover = _r2(
            allocator.allocate_fifo(
                amount,
                date=date_paid,
                payment_method=method,
                transaction_reference=tx_ref,
                comment=note or "Bulk payment (FIFO)",
                received_by=staff,
            )
        )

        try:
            allocator.recompute_previous_balance_fields()
        except Exception:
            logger.exception("Failed to recompute previous-balance fields after student FIFO payment")

        after_wallet = _student_wallet(self.student)

        if _wants_json(self.request):
            return JsonResponse(
                {
                    "ok": True,
                    "student_id": self.student.pk,
                    "student": str(self.student),
                    "amount_entered": float(_r2(amount)),
                    "before_outstanding": float(before_outstanding),
                    "wallet_before": float(before_wallet),
                    "wallet_after": float(after_wallet),
                    "wallet_leftover": float(leftover),
                    "message": (
                        f"Payment recorded. Overpayment {leftover:.2f} recorded as student credit."
                        if leftover > 0 else
                        "Payment recorded."
                    ),
                    "redirect_url": self.get_success_url(),
                }
            )

        if leftover > 0:
            messages.info(self.request, f"Overpayment {leftover:.2f} recorded as student credit.")

        messages.success(self.request, "Payment recorded.")
        return redirect(self.get_success_url())


class AdvanceReceiptCreateView(LoginRequiredMixin, PermissionRequiredMixin, CreateView):
    """
    Manual wallet top-up.

    IMPORTANT
    ---------
    - do not manually add StudentAccount credit here
    - AdvanceReceipt.save() owns wallet top-up + mirrored ledger receipt
    - Advanced UX:
        * optional redirect to wallet history
        * current wallet context when student is known
        * JSON response support
    """
    model = AdvanceReceipt
    form_class = AdvanceReceiptForm
    template_name = "finance/advance_receipt_form.html"
    permission_required = "finance.add_advancereceipt"
    success_url = reverse_lazy("invoice-list")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)

        student_id = None
        if self.request.method == "POST":
            student_id = self.request.POST.get("student")
        else:
            student_id = self.request.GET.get("student")

        student = None
        wallet_balance = Decimal("0.00")

        if student_id:
            student = Student.objects.filter(pk=student_id).select_related("current_class").first()
            if student:
                wallet_balance = _student_wallet(student)

        ctx.update(
            selected_student=student,
            wallet_balance=_r2(wallet_balance),
        )
        return ctx

    def get_success_url(self):
        next_url = (self.request.POST.get("next") or self.request.GET.get("next") or "").strip()
        if next_url:
            return next_url

        if getattr(self, "object", None) and getattr(self.object, "student_id", None):
            try:
                return reverse("wallet-history", kwargs={"pk": self.object.student_id})
            except Exception:
                pass

        return str(self.success_url)

    @transaction.atomic
    def form_valid(self, form):
        form.instance.received_by = getattr(self.request.user, "staff", None)

        student = form.cleaned_data.get("student")
        before_wallet = _student_wallet(student) if student else Decimal("0.00")

        resp = super().form_valid(form)

        after_wallet = _student_wallet(self.object.student) if getattr(self, "object", None) else before_wallet

        if _wants_json(self.request):
            return JsonResponse(
                {
                    "ok": True,
                    "advance_receipt_id": self.object.pk,
                    "student_id": self.object.student_id,
                    "student": str(self.object.student),
                    "amount_received": float(_r2(self.object.amount_received)),
                    "wallet_before": float(_r2(before_wallet)),
                    "wallet_after": float(_r2(after_wallet)),
                    "redirect_url": self.get_success_url(),
                    "message": "Advance / credit top-up recorded.",
                }
            )

        messages.success(self.request, "Advance / credit top-up recorded.")
        return resp


def _wallet_fallback_entries(student: Student):
    """
    Build a wallet timeline even when WalletEntry relation/model is unavailable.

    IN  -> AdvanceReceipt
    OUT -> CREDIT receipts applied to invoices
    """
    entries = []

    adv_qs = (
        AdvanceReceipt.objects.filter(student=student)
        .select_related("received_by")
        .order_by("-date_received", "-id")
    )
    for adv in adv_qs:
        entries.append(
            {
                "timestamp": getattr(adv, "created_at", None) or adv.date_received,
                "date": adv.date_received,
                "direction": "IN",
                "amount": _r2(adv.amount_received),
                "reference": getattr(adv, "transaction_ref", "") or "",
                "kind": "Wallet top-up",
                "description": getattr(adv, "comment", "") or "Advance receipt / wallet funding",
                "source": adv,
            }
        )

    credit_qs = (
        Receipt.objects.filter(invoice__student=student, payment_method="CREDIT")
        .select_related("invoice")
        .order_by("-date_paid", "-id")
    )
    for r in credit_qs:
        inv = getattr(r, "invoice", None)
        entries.append(
            {
                "timestamp": getattr(r, "created_at", None) or r.date_paid,
                "date": r.date_paid,
                "direction": "OUT",
                "amount": _r2(r.amount_paid),
                "reference": getattr(r, "transaction_reference", "") or "",
                "kind": "Credit applied",
                "description": f"Applied to invoice {getattr(inv, 'invoice_number', inv.pk if inv else '—')}",
                "source": r,
            }
        )

    def sort_key(e):
        ts = e.get("timestamp")
        if isinstance(ts, datetime):
            return ts
        return datetime.combine(e["date"], datetime.min.time())

    entries.sort(key=sort_key, reverse=True)
    return entries


class WalletHistoryView(LoginRequiredMixin, PermissionRequiredMixin, DetailView):
    model = Student
    template_name = "finance/wallet_history.html"
    permission_required = "finance.view_studentaccount"
    context_object_name = "student"

    def get_queryset(self):
        qs = Student.objects.select_related("current_class")
        if WalletEntry is not None and hasattr(Student, "wallet_entries"):
            qs = qs.prefetch_related(
                Prefetch("wallet_entries", queryset=WalletEntry.objects.order_by("-created_at"))  # type: ignore
            )
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        student = self.object
        account = StudentAccount.objects.filter(student=student).first()

        entries = []
        used_wallet_entry_relation = False

        if WalletEntry is not None and hasattr(student, "wallet_entries"):
            try:
                raw_entries = list(student.wallet_entries.all())  # type: ignore
                if raw_entries:
                    used_wallet_entry_relation = True
                    entries = [
                        {
                            "timestamp": getattr(e, "created_at", None),
                            "date": getattr(e, "created_at", None).date() if getattr(e, "created_at", None) else None,
                            "direction": getattr(e, "direction", ""),
                            "amount": _r2(getattr(e, "amount", 0)),
                            "reference": getattr(e, "reference", "") or getattr(e, "transaction_reference", "") or "",
                            "kind": getattr(e, "entry_type", "") or getattr(e, "kind", "") or "Wallet entry",
                            "description": getattr(e, "description", "") or getattr(e, "comment", "") or "",
                            "source": e,
                        }
                        for e in raw_entries
                    ]
            except Exception:
                entries = []

        if not entries:
            entries = _wallet_fallback_entries(student)

        total_in = _r2(sum((e["amount"] for e in entries if e.get("direction") == "IN"), Decimal("0.00"))) if entries else Decimal("0.00")
        total_out = _r2(sum((e["amount"] for e in entries if e.get("direction") == "OUT"), Decimal("0.00"))) if entries else Decimal("0.00")

        current_balance = Decimal(getattr(account, "credit_balance", 0) or 0) if account else Decimal("0.00")
        current_balance = current_balance if current_balance > 0 else Decimal("0.00")

        ctx.update(
            account=account,
            entries=entries,
            total_in=_r2(total_in),
            total_out=_r2(total_out),
            current_balance=_r2(current_balance),
            using_wallet_entries=used_wallet_entry_relation,
            now=timezone.now(),
        )
        return ctx

    def render_to_response(self, context, **response_kwargs):
        if not _wants_json(self.request):
            return super().render_to_response(context, **response_kwargs)

        student = self.object
        entries = context.get("entries", [])

        return JsonResponse(
            {
                "student": {
                    "id": student.pk,
                    "name": str(student),
                    "registration_number": getattr(student, "registration_number", ""),
                    "current_class": getattr(getattr(student, "current_class", None), "name", ""),
                },
                "wallet": {
                    "current_balance": float(context.get("current_balance", Decimal("0.00"))),
                    "total_in": float(context.get("total_in", Decimal("0.00"))),
                    "total_out": float(context.get("total_out", Decimal("0.00"))),
                },
                "entries": [
                    {
                        "direction": e.get("direction"),
                        "amount": float(_r2(e.get("amount", 0))),
                        "date": e.get("date").isoformat() if e.get("date") else None,
                        "reference": e.get("reference", ""),
                        "kind": e.get("kind", ""),
                        "description": e.get("description", ""),
                    }
                    for e in entries
                ],
            }
        )


# ===========================================================================
# Lightweight JSON endpoints used by forms# ===========================================================================
# Lightweight JSON endpoints used by forms
# ===========================================================================
@require_GET
@login_required
def student_search(request: HttpRequest) -> JsonResponse:
    term = (request.GET.get("q") or "").strip()
    sess = request.GET.get("session_id")
    trm = request.GET.get("term_id")

    qs = Student.objects.filter(
        Q(firstname__icontains=term) | Q(surname__icontains=term),
        current_status="active",
        completed=False,
        current_class__isnull=False,
    )
    if sess and trm:
        ids = StudentTermAssignment.objects.filter(
            academic_session_id=sess, academic_term_id=trm
        ).values_list("student_id", flat=True)
        qs = qs.filter(id__in=ids)

    return JsonResponse({"results": [{"id": s.id, "text": f"{s.firstname} {s.surname}"} for s in qs[:10]]})


@require_GET
@login_required
def get_school_fees(request: HttpRequest) -> JsonResponse:
    """
    Return one SchoolFees row for preview/suggestion logic.

    Accepts:
      - session_id + category
      OR
      - school_fees_id

    Returns:
      {
        "id": 3,
        "category": "TUITION",
        "session_id": 7,
        "session_name": "2026",
        "annual": 1200000.0,
        "installment": 400000.0,
        "installments_count": 3,
      }
    """
    sess = (request.GET.get("session_id") or "").strip()
    category = (request.GET.get("category") or "").strip()
    sfid = (request.GET.get("school_fees_id") or "").strip()

    sf = None

    if sfid:
        sf = SchoolFees.objects.filter(pk=sfid).select_related("session").first()
    elif sess and category:
        sf = (
            SchoolFees.objects.filter(session_id=sess, category=category)
            .select_related("session")
            .order_by("id")
            .first()
        )
        if not sf:
            sf = (
                SchoolFees.objects.filter(session_id=sess, category__iexact=category)
                .select_related("session")
                .order_by("id")
                .first()
            )
    else:
        return JsonResponse({"error": "Missing school_fees_id or (session_id + category)"}, status=400)

    if not sf:
        return JsonResponse({"error": "School-fees row not found"}, status=404)

    try:
        installment_amount = sf.installment_amount()
    except Exception:
        installment_amount = 0

    try:
        installments_count = Installment.objects.count() or 1
    except Exception:
        installments_count = 1

    return JsonResponse(
        {
            "id": sf.id,
            "category": sf.category,
            "session_id": sf.session_id,
            "session_name": str(getattr(sf, "session", "")),
            "annual": float(_r2(getattr(sf, "annual_amount", 0))),
            "installment": float(_r2(installment_amount)),
            "installments_count": int(installments_count),
        }
    )


@require_GET
@login_required
def get_student_class(request: HttpRequest) -> JsonResponse:
    sid, sess, trm = (request.GET.get(k) for k in ("student_id", "session_id", "term_id"))
    if not all([sid, sess, trm]):
        return JsonResponse({"error": "Missing parameters"}, status=400)

    student = Student.objects.filter(id=sid).select_related("current_class").first()
    if not student:
        return JsonResponse({"error": "Student not found"}, status=404)

    if not StudentTermAssignment.objects.filter(student_id=sid, academic_session_id=sess, academic_term_id=trm).exists():
        return JsonResponse({"error": "Student not registered"}, status=400)

    cls = student.current_class
    if not cls:
        return JsonResponse({"error": "Student has no class"}, status=400)
    return JsonResponse({"class_id": cls.id, "class_name": cls.name})


@require_GET
@login_required
def get_student_balance(request: HttpRequest) -> JsonResponse:
    """
    Previous balance BEFORE the target cycle (session, installment).

    Source of truth:
    - _previous_balance_before(...)
    - _previous_due_breakdown(...)

    Returns:
        {
            "balance": 120000.0,
            "same_session": 40000.0,
            "other_sessions": 80000.0,
        }
    """
    sid = request.GET.get("student_id")
    sess = request.GET.get("session_id")
    inst = request.GET.get("installment_id")

    if not all([sid, sess, inst]):
        return JsonResponse({"error": "Missing parameters"}, status=400)

    student = Student.objects.filter(pk=sid).first()
    if not student:
        return JsonResponse({"error": "Student not found"}, status=404)

    balance = _previous_balance_before(student, sess, inst)
    same_session, other_sessions = _previous_due_breakdown(student, sess, inst)

    return JsonResponse(
        {
            "balance": float(_r2(balance)),
            "same_session": float(_r2(same_session)),
            "other_sessions": float(_r2(other_sessions)),
        }
    )


@require_GET
@login_required
def get_remaining_balance(request: HttpRequest) -> JsonResponse:
    """
    Remaining allowable invoice amount for a given school-fees category
    within the selected session.

    IMPORTANT:
    - This endpoint is about ANNUAL CATEGORY CAP inside the chosen session.
    - It is NOT the arrears/previous-balance endpoint.
    - Previous balance is handled by get_student_balance(...).

    Query params:
        student_id
        session_id
        invoice_id (optional, when editing)
        school_fees_id OR category
        invoice_amount (optional preview amount)

    Returns:
        {
            "remaining_balance": 50000.0,
            "raw_remaining": -10000.0,
            "annual": 300000.0,
            "total_existing": 260000.0,
            "entered_amount": 50000.0,
            "can_create": false,
        }
    """
    sid = request.GET.get("student_id")
    sess = request.GET.get("session_id")
    inv_id = request.GET.get("invoice_id")
    sfid = request.GET.get("school_fees_id")
    cat = request.GET.get("category")

    try:
        amount = Decimal(request.GET.get("invoice_amount", "0") or 0)
    except Exception:
        amount = Decimal("0.00")

    amount = _r2(amount)

    if not (sid and sess):
        return JsonResponse({"error": "Missing parameters"}, status=400)

    student = Student.objects.filter(pk=sid).first()
    if not student:
        return JsonResponse({"error": "Student not found"}, status=404)

    sf = None
    inv_filter = Q()

    if sfid:
        sf = SchoolFees.objects.filter(id=sfid, session_id=sess).first()
        inv_filter = Q(school_fees_id=sfid)
    elif cat:
        sf = SchoolFees.objects.filter(session_id=sess, category=cat).first()
        inv_filter = Q(school_fees__category=cat)
    else:
        return JsonResponse({"error": "Missing school_fees_id or category"}, status=400)

    if not sf:
        return JsonResponse({"error": "School-fees row not found"}, status=404)

    qs = Invoice.objects.filter(student=student, session_id=sess).filter(inv_filter)

    if inv_id:
        qs = qs.exclude(id=inv_id)

    total_existing = sum((_invoice_expected(i) for i in qs), Decimal("0.00"))
    total_existing = _r2(total_existing)

    annual_amount = _r2(Decimal(sf.annual_amount or 0))
    raw_remaining = _r2(annual_amount - total_existing - amount)
    remaining_balance = _r2(raw_remaining if raw_remaining > 0 else Decimal("0.00"))

    return JsonResponse(
        {
            "remaining_balance": float(remaining_balance),
            "raw_remaining": float(raw_remaining),
            "annual": float(annual_amount),
            "total_existing": float(total_existing),
            "entered_amount": float(amount),
            "can_create": raw_remaining >= 0,
        }
    )


@require_GET
@login_required
def get_uniform_price(request: HttpRequest) -> JsonResponse:
    utid = request.GET.get("type") or request.GET.get("id")
    name = (request.GET.get("name") or "").strip()

    ut = None
    if utid:
        ut = UniformType.objects.filter(pk=utid).first()
    if not ut and name:
        ut = UniformType.objects.filter(name__iexact=name).first()

    if not ut:
        return JsonResponse({"error": "Not found"}, status=404)
    return JsonResponse({"id": ut.id, "name": ut.name, "price": float(ut.price)})


@require_GET
@login_required
def student_info_api(request: HttpRequest, student_id: int) -> JsonResponse:
    student = get_object_or_404(Student.objects.select_related("current_class"), pk=student_id)
    cls = student.current_class
    if not cls:
        return JsonResponse({"error": "No class assigned"}, status=400)

    return JsonResponse(
        {
            "id": student.id,
            "full_name": f"{student.firstname} {student.surname}",
            "registration": student.registration_number or "N/A",
            "current_class": cls.name,
            "current_class_id": cls.id,
            "gender": student.gender,
            "status": student.current_status,
        }
    )


# ===========================================================================
# PDFs (invoice + receipt)
# ===========================================================================
def _invoice_pdf_ctx(inv: Invoice) -> dict[str, Any]:
    exp_this = _invoice_expected(inv)
    paid_this = _invoice_paid(inv)
    bal_this = _r2(exp_this - paid_this)

    due_this = _r2(bal_this) if bal_this > 0 else Decimal("0.00")
    credit_on_invoice = _r2(-bal_this) if bal_this < 0 else Decimal("0.00")

    sess_qs = (
        Invoice.objects.filter(student=inv.student, session=inv.session)
        .select_related("installment")
        .prefetch_related("receipts")
    )

    rows, tot_exp, tot_cash, tot_credit = [], Decimal(0), Decimal(0), Decimal(0)
    for i in sess_qs:
        exp = _invoice_expected(i)
        cash = sum(Decimal(r.amount_paid) for r in i.receipts.all() if r.payment_method != "CREDIT")
        credit = sum(Decimal(r.amount_paid) for r in i.receipts.all() if r.payment_method == "CREDIT")
        bal = _r2(exp - cash - credit)

        rows.append(
            {
                "inst_id": i.installment_id,
                "inst": i.installment.name if i.installment_id else "Extra/Other",
                "invoice_no": i.invoice_number,
                "expected": _r2(exp),
                "cash": _r2(cash),
                "credit": _r2(credit),
                "balance": bal,
                "due": _r2(bal) if bal > 0 else Decimal("0.00"),
                "overpay": _r2(-bal) if bal < 0 else Decimal("0.00"),
                "status": (getattr(i, "status", "") or "").upper(),
                "_cycle_key": _invoice_cycle_key(i),
            }
        )
        tot_exp += exp
        tot_cash += cash
        tot_credit += credit

    rows.sort(key=lambda r: r["_cycle_key"])
    for r in rows:
        r.pop("_cycle_key", None)

    prev_same, prev_other = _previous_due_breakdown(
        inv.student,
        inv.session_id,
        inv.installment_id,
    )
    prev_due = _r2(prev_same + prev_other)

    wallet_credit = _student_wallet(inv.student)

    return {
        "invoice": inv,
        "rows": rows,
        "receipts": inv.receipts.all().order_by("date_paid", "id"),
        "tot_exp": _r2(tot_exp),
        "tot_cash": _r2(tot_cash),
        "tot_credit": _r2(tot_credit),
        "tot_bal": _r2(tot_exp - tot_cash - tot_credit),
        "previous_balance": prev_due,
        "previous_balance_same_session": prev_same,
        "previous_balance_other_sessions": prev_other,
        "due_this": due_this,
        "overall_balance": _r2(prev_due + due_this),
        "total_paid_this": _r2(paid_this),
        "credit_on_invoice": credit_on_invoice,
        "wallet_credit": wallet_credit,
        "now": timezone.now(),
        "banks": BANKS,
    }


@login_required
def invoice_view(request: HttpRequest, pk: int) -> HttpResponse:
    invoice = get_object_or_404(Invoice, pk=pk)
    return render(request, "finance/invoice_print.html", _invoice_pdf_ctx(invoice))


@login_required
def generate_invoice(request: HttpRequest, pk: int) -> HttpResponse:
    invoice = get_object_or_404(Invoice, pk=pk)
    ctx = _invoice_pdf_ctx(invoice)
    pdf = _render_pdf("finance/invoice_pdf_template.html", ctx)
    if not pdf:
        return HttpResponse("PDF generation failed.", status=500)
    resp = HttpResponse(pdf, content_type="application/pdf")
    resp["Content-Disposition"] = f'attachment; filename=invoice_{invoice.invoice_number}.pdf'
    return resp


@login_required
def receipt_view(request: HttpRequest, receipt_id: int) -> HttpResponse:
    receipt = get_object_or_404(Receipt, pk=receipt_id)
    return render(request, "finance/receipt_print.html", {"receipt": receipt})


@login_required
def generate_receipt(request: HttpRequest, pk: int) -> HttpResponse:
    receipt = get_object_or_404(Receipt, pk=pk)
    pdf = _render_pdf("finance/receipt_pdf_template.html", {"receipt": receipt})
    if not pdf:
        return HttpResponse("PDF generation failed.", status=500)
    resp = HttpResponse(pdf, content_type="application/pdf")
    resp["Content-Disposition"] = f'attachment; filename=receipt_{getattr(receipt, "receipt_number", receipt.id)}.pdf'
    return resp


# ===========================================================================
# Uniforms & Student-uniform payments
# ===========================================================================
@login_required
def uniform_list(request: HttpRequest) -> HttpResponse:
    session, _, _ = _current_cycle()
    session_id = request.GET.get("session") or getattr(session, "id", None)
    class_id = request.GET.get("class")

    sessions = AcademicSession.objects.all()
    classes = StudentClass.objects.all()

    uniforms_qs = Uniform.objects.none()
    if session_id:
        uniforms_qs = Uniform.objects.filter(session_id=session_id)
        if class_id:
            uniforms_qs = uniforms_qs.filter(student_class_id=class_id)
        uniforms_qs = uniforms_qs.select_related("student", "student_class", "uniform_type").order_by(
            "student__surname", "student__firstname", "student_class__name"
        )

    summary: dict[str, dict[str, Any]] = {}
    for u in uniforms_qs:
        key = f"{u.student_id}_{u.student_class_id}"
        row = summary.setdefault(
            key,
            {
                "student": u.student,
                "student_class": u.student_class.name if u.student_class else "",
                "total_payable": Decimal(0),
                "total_paid": Decimal(0),
                "balance": Decimal(0),
                "types_bought": [],
                "student_uniform_id": None,
            },
        )
        row["total_payable"] += Decimal(u.price or 0)
        row["types_bought"].append({"type": u.uniform_type.name, "qty": u.quantity, "id": str(u.id)})

    payments = StudentUniform.objects.filter(session_id=session_id).select_related("student", "student_class")
    for p in payments:
        k = f"{p.student_id}_{p.student_class_id}"
        if k in summary:
            summary[k]["total_paid"] += Decimal(p.amount or 0)
            summary[k]["student_uniform_id"] = str(p.id)

    for row in summary.values():
        row["balance"] = _r2(row["total_payable"] - row["total_paid"])

    return render(
        request,
        "finance/uniform_list.html",
        {
            "uniform_data": summary,
            "sessions": sessions,
            "selected_session": AcademicSession.objects.filter(id=session_id).first(),
            "student_classes": classes,
            "selected_class_id": class_id,
        },
    )


@login_required
def student_uniform_list(request: HttpRequest) -> HttpResponse:
    qs = StudentUniform.objects.select_related("student", "student_class", "session", "term").order_by(
        "student__surname", "student__firstname", "-id"
    )
    if sid := request.GET.get("session"):
        qs = qs.filter(session_id=sid)
    if tid := request.GET.get("term"):
        qs = qs.filter(term_id=tid)
    if cid := request.GET.get("class"):
        qs = qs.filter(student_class_id=cid)

    ctx = {
        "payments": qs,
        "sessions": AcademicSession.objects.all(),
        "terms": AcademicTerm.objects.all(),
        "student_classes": StudentClass.objects.all(),
        "selected_session": request.GET.get("session", ""),
        "selected_term": request.GET.get("term", ""),
        "selected_class": request.GET.get("class", ""),
    }
    return render(request, "finance/student_uniform_list.html", ctx)


@login_required
def uniform_create(request: HttpRequest) -> HttpResponse:
    formset = UniformFormSet(request.POST or None)
    if request.method == "POST" and formset.is_valid():
        session, term, _ = _current_cycle()
        for frm in formset:
            if frm.cleaned_data:
                u = frm.save(commit=False)
                u.session = session
                u.term = term
                u.save()
        messages.success(request, "Uniform entries created.")
        return redirect("uniform_list")

    student_class_map = {
        str(s.id): str(s.current_class_id)
        for s in Student.objects.filter(current_status="active", completed=False, current_class__isnull=False)
    }
    prices = {str(ut.id): float(ut.price) for ut in UniformType.objects.all()}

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


@login_required
def uniform_detail(request: HttpRequest, student_id: int) -> HttpResponse:
    session, term, _ = _current_cycle()
    student = get_object_or_404(Student, pk=student_id)

    uniforms = Uniform.objects.filter(student=student, **({"session": session} if session else {})).select_related(
        "uniform_type"
    ).order_by("uniform_type__name")

    total_payable = sum((Decimal(u.price or 0) for u in uniforms), Decimal(0))
    total_paid = StudentUniform.objects.filter(student=student, **({"session": session} if session else {})).aggregate(
        t=Sum("amount")
    )["t"] or Decimal(0)
    balance = _r2(total_payable - total_paid)

    return render(
        request,
        "finance/uniform_detail.html",
        {
            "student": student,
            "uniforms": uniforms,
            "total_used": _r2(total_payable),
            "total_paid": _r2(total_paid),
            "balance": balance,
            "session": session,
            "term": term,
        },
    )


@login_required
def uniform_update(request: HttpRequest, pk: int) -> HttpResponse:
    uniform = get_object_or_404(Uniform, pk=pk)
    form = UniformForm(request.POST or None, instance=uniform)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Uniform updated.")
        return redirect("uniform_list")
    prices = {str(ut.id): float(ut.price) for ut in UniformType.objects.all()}
    return render(request, "finance/uniform_update.html", {"form": form, "uniform_type_prices": prices})


@login_required
def uniform_delete(request: HttpRequest, pk: int) -> HttpResponse:
    uniform = get_object_or_404(Uniform, pk=pk)
    if request.method == "POST":
        uniform.delete()
        messages.success(request, "Uniform deleted.")
        return redirect("uniform_list")
    return render(request, "finance/uniform_confirm_delete.html", {"uniform": uniform})


@login_required
def student_uniform_create(request: HttpRequest, student_id: int) -> HttpResponse:
    student = get_object_or_404(Student, pk=student_id)
    student_class_id = request.GET.get("class") or getattr(student.current_class, "id", None)
    student_class = get_object_or_404(StudentClass, pk=student_class_id)

    session, term, _ = _current_cycle()
    payment = StudentUniform.objects.filter(
        student=student, session=session, term=term, student_class=student_class
    ).first()

    form = StudentUniformForm(request.POST or None, instance=payment)
    if request.method == "POST" and form.is_valid():
        obj = form.save(commit=False)
        obj.student = student
        obj.session = session
        obj.term = term
        obj.student_class = student_class
        obj.save()
        messages.success(request, "Payment recorded.")
        return redirect("uniform_list")

    return render(
        request,
        "finance/student_uniform_form.html",
        {"form": form, "student": student, "student_class": student_class},
    )


@login_required
def student_uniform_update(request: HttpRequest, pk: int) -> HttpResponse:
    payment = get_object_or_404(StudentUniform, pk=pk)
    form = StudentUniformForm(request.POST or None, instance=payment)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Payment updated.")
        return redirect("uniform_list")
    return render(
        request,
        "finance/student_uniform_form.html",
        {"form": form, "student": payment.student, "student_class": payment.student_class},
    )


@login_required
def student_uniform_delete(request: HttpRequest, pk: int) -> HttpResponse:
    payment = get_object_or_404(StudentUniform, pk=pk)
    if request.method == "POST":
        payment.delete()
        messages.success(request, "Payment deleted.")
        return redirect("uniform_list")
    return render(request, "finance/student_uniform_confirm_delete.html", {"student_uniform": payment})


class UniformTypeListView(LoginRequiredMixin, PermissionRequiredMixin, ListView):
    model = UniformType
    permission_required = "finance.view_uniformtype"
    template_name = "finance/uniformtype_list.html"
    ordering = ["name"]


class _UTBase(LoginRequiredMixin, PermissionRequiredMixin):
    model = UniformType
    form_class = UniformTypeForm
    template_name = "finance/uniformtype_form.html"
    success_url = reverse_lazy("uniformtype_list")


class UniformTypeCreateView(_UTBase, CreateView):
    permission_required = "finance.add_uniformtype"


class UniformTypeUpdateView(_UTBase, UpdateView):
    permission_required = "finance.change_uniformtype"


class UniformTypeDeleteView(LoginRequiredMixin, PermissionRequiredMixin, DeleteView):
    model = UniformType
    permission_required = "finance.delete_uniformtype"
    template_name = "finance/uniformtype_confirm_delete.html"
    success_url = reverse_lazy("uniformtype_list")