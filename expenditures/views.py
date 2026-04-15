# apps/expenditures/views.py
from __future__ import annotations
import calendar
import logging
from datetime import timedelta
from decimal import Decimal
from statistics import mean, pstdev
from typing import Any, Final
from django.contrib import messages
from django.contrib.auth.mixins import (
    LoginRequiredMixin,
    PermissionRequiredMixin,
    UserPassesTestMixin,
)
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import (
    Avg,
    Case,
    CharField,
    Count,
    DecimalField,
    ExpressionWrapper,
    F,
    IntegerField,
    OuterRef,
    Q,
    Subquery,
    Sum,
    Value,
    When,
)
from django.db.models.functions import Cast, Coalesce, ExtractMonth, TruncMonth
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404
from django.template.loader import render_to_string
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View
from django.views.decorators.csrf import csrf_exempt
from django.views.generic import (
    CreateView,
    DeleteView,
    DetailView,
    ListView,
    TemplateView,
    UpdateView,
)

# PDF
try:
    from weasyprint import CSS, HTML
    WEASYPRINT_AVAILABLE = True
except Exception:  # pragma: no cover - optional runtime dependency
    CSS = HTML = None
    WEASYPRINT_AVAILABLE = False

# App imports
from apps.corecode.models import AcademicSession
from apps.finance.models import Budget, SalaryInvoice
from .forms import (
    BudgetLineForm,
    DailyConsumptionForm,
    ExpenseSheetForm,
    KitchenPurchaseSheetForm,
    ProcessedProductForm,
    ProcessingBatchForm,
    SeasonalProductForm,
    SeasonalProductQuickForm,
    SeasonalPurchaseForm,
    ExpenseLineFormSet,
    KitchenPurchaseLineFormSet,
)
from .mixins import ApprovalAuditMixin, HTMXPartialMixin, LowStockMixin, SuccessMessageMixin, _SeasonalPurchaseSaveMixin
from .models import (
    BudgetLine,
    DailyConsumption,
    ExpenseLine,
    ExpenseSheet,
    KitchenPurchaseLine,
    KitchenPurchaseSheet,
    Notification,
    ProcessedProduct,
    ProcessingBatch,
    SeasonalProduct,
    SeasonalPurchase,
    SheetStatus,
    Unit,
)
from .utils import OUT_DEC, D0, resolve_sheet_ordering
from .selectors import build_stock_dashboard_payload, notification_summary_for

log = logging.getLogger(__name__)

# ──────────────────── numeric helpers (single source of truth) ────────────────────
DECIMAL: Final = OUT_DEC # use as output_field
DEC_ZERO: Final = D0 # Python Decimal zero
ZERO_VAL: Final = Value(DEC_ZERO, output_field=DECIMAL) # DB expression zero
DEC = DECIMAL # compat alias

# ──────────────────────────────────────────────────────────────────────────────
# Helpers for BAG/KG (DB-safe + python-safe)
# ──────────────────────────────────────────────────────────────────────────────
DEC_DB = DecimalField(max_digits=18, decimal_places=3)
ZERO_DB = Value(Decimal("0.000"), output_field=DEC_DB)

def _truthy(val: str) -> bool:
    return str(val).lower() in ("1", "true", "t", "yes", "y", "on")

# ══════════════════════════════════════
# 0) JSON helpers (stock lookups)
# ══════════════════════════════════════
@method_decorator(csrf_exempt, name="dispatch")
class RawStockJSON(LoginRequiredMixin, View):
    def get(self, r: HttpRequest, *_a: Any, **_kw: Any):
        p = SeasonalProduct.objects.filter(pk=r.GET.get("product_id")).first()
        return JsonResponse({"stock_raw": float(p.stock_raw if p else 0)})

@method_decorator(csrf_exempt, name="dispatch")
class ProcessedStockJSON(LoginRequiredMixin, View):
    def get(self, r: HttpRequest, *_a: Any, **_kw: Any):
        p = ProcessedProduct.objects.filter(pk=r.GET.get("product_id")).first()
        return JsonResponse({"stock_on_hand": float(p.stock_on_hand if p else 0)})

@method_decorator(csrf_exempt, name="dispatch")
class ConsumableStockJSON(LoginRequiredMixin, View):
    """
    GET ?consumable=p:<id> -> processed product stock_on_hand
        ?consumable=s:<id> -> seasonal stock_raw
    """
    def get(self, r: HttpRequest, *_a: Any, **_kw):
        tag = r.GET.get("consumable")
        if not tag or ":" not in tag:
            return JsonResponse({"error": "bad request"}, status=400)
        k, _id = tag.split(":", 1)
        if k == "p":
            p = ProcessedProduct.objects.select_related("source_product").filter(pk=_id).first()
            if not p:
                return JsonResponse({"error": "not found"}, status=404)
            return JsonResponse(
                {
                    "kind": "processed",
                    "name": p.name,
                    "unit": p.unit,
                    "source": p.source_product.name if p.source_product_id else "",
                    "available": float(p.stock_on_hand),
                }
            )
        s = SeasonalProduct.objects.filter(pk=_id).first()
        if not s:
            return JsonResponse({"error": "not found"}, status=404)
        return JsonResponse(
            {
                "kind": "raw",
                "name": s.name,
                "unit": s.unit,
                "source": s.name,
                "available": float(s.stock_raw),
            }
        )




# Generic SingleObjectActionView & SuperuserOnly (MUHIMU – ilikuwa imepotea)
# ══════════════════════════════════════
class SuperuserOnly(UserPassesTestMixin):
    def test_func(self):
        return self.request.user.is_superuser

    def handle_no_permission(self):
        raise PermissionDenied("Only a superuser can perform this action.")

class SingleObjectActionView(LoginRequiredMixin, ApprovalAuditMixin, View):
    http_method_names = ["post"]
    model = None
    success_message = "Done."
    success_url: str | None = None
    detail_url_name: str | None = None
    action_code: str = "action"

    def get_success_url(self, obj):
        next_url = self.request.POST.get("next") or self.request.GET.get("next")
        if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={self.request.get_host()}):
            return next_url
        if self.success_url:
            return self.success_url
        if self.detail_url_name:
            return reverse(self.detail_url_name, args=[obj.pk])
        if hasattr(obj, "get_absolute_url"):
            return obj.get_absolute_url()
        return reverse("sheet_list")

    def post(self, r: HttpRequest, pk: int):
        obj = get_object_or_404(self.model, pk=pk)
        try:
            with transaction.atomic():
                self.perform_action(obj, r.user)
                self.approval_audit_sync(obj, self.action_code, notes=self.success_message)
        except ValidationError as e:
            msg = "; ".join(getattr(e, "messages", [str(e)]))
            messages.error(r, msg)
        else:
            messages.success(r, self.success_message)
        return HttpResponseRedirect(self.get_success_url(obj))

    def perform_action(self, obj, user):
        raise NotImplementedError



# ══════════════════════════════════════
# 1) Expenditures dashboard (analytics + forecasts)
# ══════════════════════════════════════
class ExpenditureDashboardView(LoginRequiredMixin, LowStockMixin, HTMXPartialMixin, TemplateView):
    template_name = "expenditures/dashboard.html"

    def dispatch(self, request, *args, **kwargs):
        g = request.GET
        self.year = int(g.get("year") or timezone.localdate().year)
        self.budget_id = g.get("budget") or None
        return super().dispatch(request, *args, **kwargs)

    # --- helpers ---
    def _money_monthly(self, qs, date_field: str, value_expr):
        """Return {month:int -> float} for selected calendar year in one SQL pass."""
        yr = self.year
        rows = (
            qs.filter(**{f"{date_field}__year": yr})
            .annotate(m=ExtractMonth(F(date_field)))
            .values("m")
            .annotate(v=Coalesce(Sum(value_expr, output_field=DECIMAL), ZERO_VAL))
        )
        return {r["m"]: float(r["v"]) for r in rows}

    def get_context_data(self, **kw):
        ctx = super().get_context_data(**kw)
        yr = self.year
        bid = self.budget_id
        # ---------- filtered base querysets ----------
        exp_ok = ExpenseLine.objects.filter(sheet__status=SheetStatus.APPROVED, date__year=yr)
        sea_qs = SeasonalPurchase.objects.filter(date__year=yr)
        kit_ln = KitchenPurchaseLine.objects.filter(sheet__date__year=yr)
        proc_q = ProcessingBatch.objects.filter(date__year=yr)
        if bid:
            exp_ok = exp_ok.filter(sheet__budget_id=bid)
            sea_qs = sea_qs.filter(budget_id=bid)
            kit_ln = kit_ln.filter(sheet__budget_id=bid)
            proc_q = proc_q.filter(source_purchase__budget_id=bid)
        # ---------- totals ----------
        exp_total = exp_ok.aggregate(t=Coalesce(Sum("total_cost", output_field=DECIMAL), ZERO_VAL))["t"]
        sea_total = sea_qs.aggregate(t=Coalesce(Sum("total_cost", output_field=DECIMAL), ZERO_VAL))["t"]
        kit_total = kit_ln.aggregate(t=Coalesce(Sum("total_cost", output_field=DECIMAL), ZERO_VAL))["t"]
        proc_total = proc_q.aggregate(t=Coalesce(Sum("processing_fee", output_field=DECIMAL), ZERO_VAL))["t"]
        # Salary allocations (safe)
        sal_total = SalaryInvoice.objects.aggregate(
            t=Coalesce(Sum("net_salary", output_field=DECIMAL), ZERO_VAL)
        )["t"]
        if bid:
            total_alloc = Budget.objects.filter(pk=bid).aggregate(
                t=Coalesce(Sum("allocated_amount", output_field=DECIMAL), ZERO_VAL)
            )["t"]
        else:
            total_alloc = Budget.objects.aggregate(
                t=Coalesce(Sum("allocated_amount", output_field=DECIMAL), ZERO_VAL)
            )["t"]
        grand_total = (
            (exp_total or DEC_ZERO)
            + (sea_total or DEC_ZERO)
            + (kit_total or DEC_ZERO)
            + (proc_total or DEC_ZERO)
            + (sal_total or DEC_ZERO)
        )
        remaining = (total_alloc or DEC_ZERO) - grand_total
        # ---------- month series ----------
        def fill(d):
            arr = [0.0] * 12
            for m, v in (d or {}).items():
                if 1 <= m <= 12:
                    arr[m - 1] = v
            return arr
        exp_month = fill(self._money_monthly(exp_ok, "date", F("total_cost")))
        sea_month = fill(self._money_monthly(sea_qs, "date", F("total_cost")))
        kit_month = fill(self._money_monthly(kit_ln, "sheet__date", F("total_cost")))
        proc_month = fill(self._money_monthly(proc_q, "date", F("processing_fee")))
        monthly_total = [a + b + c + d for a, b, c, d in zip(exp_month, sea_month, kit_month, proc_month)]
        # ---------- approvals queue (LIVE) ----------
        approvals_qs = (
            ExpenseSheet.objects.filter(status=SheetStatus.SUBMITTED)
            .select_related("budget", "budget_line", "created_by")
            .annotate(total=Coalesce(Sum("lines__total_cost", output_field=DECIMAL), ZERO_VAL))
            .order_by("-submitted_at")[:6]
        )
        # ---------- risk bands per budget ----------
        today = timezone.localdate()
        months_elapsed = max(1, min(12, today.month if yr == today.year else 12))
        budgets = Budget.objects.annotate(
            spent_exp=Coalesce(
                Sum(
                    "expense_sheets__lines__total_cost",
                    filter=Q(expense_sheets__status=SheetStatus.APPROVED),
                    output_field=DECIMAL,
                ),
                ZERO_VAL,
            ),
            spent_sal=Coalesce(Sum("salary_invoices__net_salary", output_field=DECIMAL), ZERO_VAL),
            spent_sea=Coalesce(Sum("seasonal_purchases__total_cost", output_field=DECIMAL), ZERO_VAL),
            spent_kit=Coalesce(Sum("kitchen_purchase_sheets__lines__total_cost", output_field=DECIMAL), ZERO_VAL),
            spent_proc=Coalesce(
                Sum("seasonal_purchases__batches__processing_fee", output_field=DECIMAL),
                ZERO_VAL,
            ),
        ).only("id", "name", "allocated_amount")
        def score_risk(b):
            spent = (
                (b.spent_exp or DEC_ZERO)
                + (b.spent_sal or DEC_ZERO)
                + (b.spent_sea or DEC_ZERO)
                + (b.spent_kit or DEC_ZERO)
                + (b.spent_proc or DEC_ZERO)
            )
            remain = (b.allocated_amount or Decimal(0)) - spent
            months_left = 12 - months_elapsed
            pace = (spent / months_elapsed) if months_elapsed else Decimal(0)
            needed = (remain / months_left) if months_left else Decimal(0)
            ratio = float(needed / pace) if pace > 0 else float("inf")
            if ratio <= 1.2:
                return "green", ratio
            if ratio <= 1.6:
                return "yellow", ratio
            return "red", ratio
        red_env_serial = []
        budget_risks_serial = []
        for b in budgets:
            spent = (
                (b.spent_exp or DEC_ZERO)
                + (b.spent_sal or DEC_ZERO)
                + (b.spent_sea or DEC_ZERO)
                + (b.spent_kit or DEC_ZERO)
                + (b.spent_proc or DEC_ZERO)
            )
            if (b.allocated_amount or Decimal(0)) < spent:
                red_env_serial.append(
                    {"id": b.id, "name": b.name, "allocated": float(b.allocated_amount or 0), "spent": float(spent or 0)}
                )
            band, ratio = score_risk(b)
            budget_risks_serial.append({"id": b.id, "name": b.name, "band": band, "ratio": ratio})
        # ---------- processed KPIs ----------
        proc_prod = (
            ProcessedProduct.objects.annotate(
                prod=Coalesce(Sum("batches__output_quantity", output_field=DECIMAL), ZERO_VAL),
                cons=Coalesce(Sum("daily_consumptions__quantity_used", output_field=DECIMAL), ZERO_VAL),
            ).aggregate(
                produced=Coalesce(Sum("prod", output_field=DECIMAL), ZERO_VAL),
                consumed=Coalesce(Sum("cons", output_field=DECIMAL), ZERO_VAL),
                on_hand=Coalesce(
                    Sum(ExpressionWrapper(F("prod") - F("cons"), output_field=DECIMAL)),
                    ZERO_VAL,
                ),
            )
        )
        # ---------- YTD & anomalies ----------
        avg_monthly_spend = (grand_total / months_elapsed) if months_elapsed else Decimal(0)
        burn_rate_pct = (grand_total / total_alloc * 100) if total_alloc else Decimal(0)
        forecast_eoy = avg_monthly_spend * 12
        overshoot = (forecast_eoy - total_alloc) if total_alloc else Decimal(0)
        mu = mean(monthly_total[:months_elapsed]) if months_elapsed else 0.0
        sd = pstdev(monthly_total[:months_elapsed]) if months_elapsed >= 2 else 0.0
        threshold = mu + (1.5 * sd)
        anomalies = [
            {"idx": i + 1, "label": calendar.month_abbr[i + 1], "value": monthly_total[i]}
            for i in range(months_elapsed)
            if monthly_total[i] > threshold and monthly_total[i] > 0
        ]
        # ---------- cacheable payload ----------
        cache_key = f"exp_dash:v4:{yr}:{bid or 'all'}"
        payload = cache.get(cache_key)
        if not payload:
            payload = {
                "chart_labels": [calendar.month_abbr[i] for i in range(1, 13)],
                "chart_exp": exp_month,
                "chart_sea": sea_month,
                "chart_kit": kit_month,
                "chart_proc": proc_month,
                "filter_year": yr,
                "filter_budget": str(bid or ""),
                "now": timezone.now(),
                "total_allocated": total_alloc,
                "spent_total": grand_total,
                "remaining_all": remaining,
                "budgets_red": red_env_serial,
                "budget_risks": budget_risks_serial,
                "sheet_status": {
                    "draft": ExpenseSheet.objects.filter(status=SheetStatus.DRAFT).count(),
                    "submitted": ExpenseSheet.objects.filter(status=SheetStatus.SUBMITTED).count(),
                    "approved": ExpenseSheet.objects.filter(status=SheetStatus.APPROVED).count(),
                },
                "processed_totals": proc_prod,
                "avg_monthly_spend": avg_monthly_spend,
                "burn_rate_pct": burn_rate_pct,
                "forecast_eoy": forecast_eoy,
                "forecast_overshoot": overshoot,
                "anomalies": anomalies,
                "top_budget_lines": list(
                    exp_ok.values("sheet__budget_line__name")
                    .annotate(total=Sum("total_cost"))
                    .order_by("-total")[:5]
                ),
                "top_seasonal": list(
                    sea_qs.values("product__name")
                    .annotate(total=Sum("total_cost"))
                    .order_by("-total")[:5]
                ),
                "top_kitchen": list(
                    kit_ln.values("item_name")
                    .annotate(total=Sum("total_cost"))
                    .order_by("-total")[:5]
                ),
            }
            try:
                cache.set(cache_key, payload, 30)
            except Exception: # pragma: no cover
                log.warning("ExpenditureDashboard cache.set failed", exc_info=True)
        ctx.update(payload)
        ctx["budgets_all"] = Budget.objects.only("id", "name").order_by("name")
        ctx["selected_budget"] = Budget.objects.only("name").filter(pk=bid).first() if bid else None
        ctx["approvals"] = approvals_qs
        return ctx

# ══════════════════════════════════════
# 2) Budget lines (CRUD)
# ══════════════════════════════════════
class BudgetLineListView(LoginRequiredMixin, LowStockMixin, HTMXPartialMixin, ListView):
    model = BudgetLine
    template_name = "expenditures/budgetline_list.html"
    context_object_name = "rows"

class BudgetLineQuickCreateView(LoginRequiredMixin, View):
    http_method_names = ["post"]
    def post(self, request, *args, **kwargs):
        name = (request.POST.get("name") or "").strip()
        if not name:
            return JsonResponse({"ok": False, "error": "Weka jina la budget line."}, status=400)
        try:
            line = BudgetLine.objects.create(name=name)
        except Exception:
            return JsonResponse(
                {"ok": False, "error": "Imeshindikana kuunda budget line. Tafadhali wasiliana na admin."},
                status=400,
            )
        return JsonResponse({"ok": True, "id": line.pk, "name": str(line), "message": "Budget line imeongezwa."})

class BudgetLineCreateView(LoginRequiredMixin, SuccessMessageMixin, CreateView):
    model = BudgetLine
    form_class = BudgetLineForm
    template_name = "expenditures/budgetline_form.html"
    success_url = reverse_lazy("budgetline_list")
    success_message = "Budget line added."

class BudgetLineUpdateView(BudgetLineCreateView, UpdateView):
    success_message = "Budget line updated."

class BudgetLineDeleteView(LoginRequiredMixin, SuccessMessageMixin, DeleteView):
    model = BudgetLine
    template_name = "expenditures/budgetline_confirm_delete.html"
    success_url = reverse_lazy("budgetline_list")
    success_message = "Budget line deleted."

# ══════════════════════════════════════
# 3) Generic Base Sheet Mixin
# ══════════════════════════════════════
class _BaseSheetMixin(LoginRequiredMixin, SuccessMessageMixin):
    line_formset_class = None  # Set in subclasses

    def _formset(self, post=None, files=None):
        return self.line_formset_class(post, files, instance=getattr(self, "object", None), prefix="lines")

    def get_context_data(self, **kw: Any):
        ctx = super().get_context_data(**kw)
        ctx["lines_formset"] = self._formset(self.request.POST or None, self.request.FILES or None)
        return ctx

    def get_success_url(self):
        next_url = self.request.POST.get("next") or self.request.GET.get("next")
        if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={self.request.get_host()}):
            return next_url
        return super().get_success_url()

    def form_invalid(self, form):
        lines = self._formset(self.request.POST or None, self.request.FILES or None)
        messages.error(self.request, "Could not save — please check highlighted fields.")
        return self.render_to_response(self.get_context_data(form=form, lines_formset=lines))

    @transaction.atomic
    def form_valid(self, form):
        lines = self._formset(self.request.POST, self.request.FILES)
        if not lines.is_valid():
            return self.form_invalid(form)

        self.object = form.save(commit=False)
        if not self.object.pk:
            self.object.created_by = self.request.user
        self.object.save()
        lines.instance = self.object
        lines.save()

        intent = (self.request.POST.get("intent") or "save").lower().strip()
        if intent == "submit" and self.object.status == SheetStatus.DRAFT:
            try:
                self.object.submit(self.request.user)
                messages.success(self.request, "Sheet submitted for approval.")
            except ValidationError as e:
                messages.error(self.request, str(e))
        else:
            messages.success(self.request, self.success_message)

        if intent == "stay":
            url_name = f"{self.model._meta.model_name}_update"
            return HttpResponseRedirect(reverse(url_name, args=[self.object.pk]))
        return HttpResponseRedirect(self.get_success_url())


# Expense Sheet Views
class ExpenseSheetCreateView(_BaseSheetMixin, CreateView):
    model = ExpenseSheet
    form_class = ExpenseSheetForm
    line_formset_class = ExpenseLineFormSet
    template_name = "expenditures/sheet_edit.html"
    success_message = "Expense sheet drafted."

class ExpenseSheetUpdateView(_BaseSheetMixin, UpdateView):
    model = ExpenseSheet
    form_class = ExpenseSheetForm
    line_formset_class = ExpenseLineFormSet
    template_name = "expenditures/sheet_edit.html"
    success_message = "Expense sheet updated."

    def dispatch(self, request: HttpRequest, *a: Any, **kw: Any):
        sheet = self.get_object()
        if sheet.status != SheetStatus.DRAFT:
            return HttpResponseRedirect(reverse("sheet_detail", args=[sheet.pk]))
        return super().dispatch(request, *a, **kw)


# Kitchen Sheet Views
class KitchenPurchaseSheetCreateView(_BaseSheetMixin, CreateView):
    model = KitchenPurchaseSheet
    form_class = KitchenPurchaseSheetForm
    line_formset_class = KitchenPurchaseLineFormSet
    template_name = "expenditures/kitchen/sheet_edit.html"
    success_url = reverse_lazy("kitchen_sheet_list")
    success_message = "Kitchen purchases saved."

class KitchenPurchaseSheetUpdateView(_BaseSheetMixin, UpdateView):
    model = KitchenPurchaseSheet
    form_class = KitchenPurchaseSheetForm
    line_formset_class = KitchenPurchaseLineFormSet
    template_name = "expenditures/kitchen/sheet_edit.html"
    success_url = reverse_lazy("kitchen_sheet_list")
    success_message = "Kitchen purchases updated."

    def dispatch(self, request: HttpRequest, *a: Any, **kw: Any):
        obj = self.get_object()
        if obj.status != SheetStatus.DRAFT:
            return HttpResponseRedirect(reverse("kitchen_sheet_detail", args=[obj.pk]))
        return super().dispatch(request, *a, **kw)


# ══════════════════════════════════════
# 4) Approval Actions (Generic)
# ══════════════════════════════════════
class SheetActionView(SingleObjectActionView):
    def get_success_url(self, obj):
        next_url = self.request.POST.get("next") or self.request.GET.get("next")
        if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={self.request.get_host()}):
            return next_url
        return reverse(self.detail_url_name, args=[obj.pk])

# Expense approvals
class ExpenseSheetSubmitView(SheetActionView):
    model = ExpenseSheet
    success_message = "Sheet submitted for approval."
    detail_url_name = "sheet_detail"
    action_code = "submit"
    def perform_action(self, obj, user):
        obj.submit(user)

class ExpenseSheetApproveView(SheetActionView):
    model = ExpenseSheet
    success_message = "Sheet approved."
    detail_url_name = "sheet_detail"
    action_code = "approve"
    def perform_action(self, obj, user):
        obj.approve(user)

class ExpenseSheetRejectView(SheetActionView):
    model = ExpenseSheet
    success_message = "Sheet rejected."
    detail_url_name = "sheet_detail"
    action_code = "reject"
    def perform_action(self, obj, user):
        obj.reject(user)

class ExpenseSheetMarkPurchasedView(SuperuserOnly, SheetActionView):
    model = ExpenseSheet
    success_message = "Sheet marked as purchased."
    detail_url_name = "sheet_detail"
    action_code = "purchased"
    def perform_action(self, obj, user):
        obj.mark_purchased(user)

# Kitchen approvals
class KitchenSheetSubmitView(SheetActionView):
    model = KitchenPurchaseSheet
    success_message = "Kitchen sheet submitted for approval."
    detail_url_name = "kitchen_sheet_detail"
    action_code = "submit"
    def perform_action(self, obj, user):
        obj.submit(user)

class KitchenSheetApproveView(SheetActionView):
    model = KitchenPurchaseSheet
    success_message = "Kitchen sheet approved."
    detail_url_name = "kitchen_sheet_detail"
    action_code = "approve"
    def perform_action(self, obj, user):
        obj.approve(user)

class KitchenSheetRejectView(SheetActionView):
    model = KitchenPurchaseSheet
    success_message = "Kitchen sheet rejected."
    detail_url_name = "kitchen_sheet_detail"
    action_code = "reject"
    def perform_action(self, obj, user):
        obj.reject(user)

class KitchenSheetMarkPurchasedView(SuperuserOnly, SheetActionView):
    model = KitchenPurchaseSheet
    success_message = "Kitchen sheet marked as purchased."
    detail_url_name = "kitchen_sheet_detail"
    action_code = "purchased"
    def perform_action(self, obj, user):
        obj.mark_purchased(user)

# ══════════════════════════════════════
# 5) List & Detail Views
# ══════════════════════════════════════
class ExpenseSheetListView(LoginRequiredMixin, PermissionRequiredMixin, ListView):
    model = ExpenseSheet
    template_name = "expenditures/sheet_list.html"
    context_object_name = "rows"
    paginate_by = 40
    permission_required = "expenditures.view_expensesheet"

    def get_paginate_by(self, queryset):
        per = self.request.GET.get("per")
        if per and per.isdigit():
            per_int = int(per)
            if per_int in (20, 40, 80, 120):
                return per_int
        return self.paginate_by

    def get_queryset(self):
        request = self.request
        qs = (
            ExpenseSheet.objects.select_related("budget", "budget_line", "created_by")
            .annotate(
                lines_count=Coalesce(
                    Count("lines", distinct=True),
                    Value(0, output_field=IntegerField()),
                    output_field=IntegerField(),
                ),
                total_cost_sum=Coalesce(
                    Sum("lines__total_cost", output_field=DECIMAL),
                    ZERO_VAL,
                    output_field=DECIMAL,
                ),
            )
        )
        self.current_session = AcademicSession.objects.filter(current=True).first()
        if self.current_session:
            qs = qs.filter(academic_session=self.current_session)
        q = request.GET.get("q", "").strip()
        if q:
            qs = qs.filter(
                Q(notes__icontains=q)
                | Q(budget_line__name__icontains=q)
                | Q(budget__name__icontains=q)
                | Q(lines__item_name__icontains=q)
                | Q(created_by__first_name__icontains=q)
                | Q(created_by__last_name__icontains=q)
                | Q(created_by__username__icontains=q)
            ).distinct()
        budget_id = request.GET.get("budget")
        self.current_budget_id = budget_id or ""
        if budget_id:
            qs = qs.filter(budget_id=budget_id)
        status = request.GET.get("status")
        self.current_status = status or ""
        if status:
            try:
                qs = qs.filter(status=int(status))
            except (TypeError, ValueError):
                pass
        purchased_qs = qs.filter(status=SheetStatus.PURCHASED)
        agg = purchased_qs.aggregate(
            s=Coalesce(Sum("lines__total_cost", output_field=DECIMAL), ZERO_VAL, output_field=DECIMAL)
        )
        self.purchased_total = agg["s"] or DEC_ZERO
        key, order_fields = resolve_sheet_ordering(request)
        return qs.order_by(*order_fields)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["per"] = self.get_paginate_by(self.object_list)
        ctx["ordering"] = self.request.GET.get("ordering") or "newest"
        ctx["current_status"] = self.current_status
        ctx["current_budget_id"] = self.current_budget_id
        ctx["budgets"] = Budget.objects.all().order_by("name")
        base_qs = ExpenseSheet.objects.all()
        if getattr(self, "current_session", None):
            base_qs = base_qs.filter(academic_session=self.current_session)
        ctx["status_counts"] = {
            "DRAFT": base_qs.filter(status=SheetStatus.DRAFT).count(),
            "SUBMITTED": base_qs.filter(status=SheetStatus.SUBMITTED).count(),
            "APPROVED": base_qs.filter(status=SheetStatus.APPROVED).count(),
        }
        ctx["current_session"] = getattr(self, "current_session", None)
        ctx["purchased_total"] = getattr(self, "purchased_total", DEC_ZERO)
        return ctx

class ExpenseSheetDetailView(LoginRequiredMixin, LowStockMixin, DetailView):
    model = ExpenseSheet
    template_name = "expenditures/sheet_detail.html"
    context_object_name = "obj"

class ExpenseSheetPDFView(LoginRequiredMixin, View):
    def get(self, request, pk, *args, **kwargs):
        sheet = (
            ExpenseSheet.objects.select_related("budget", "budget_line", "created_by", "approved_by")
            .prefetch_related("lines")
            .get(pk=pk)
        )
        bw = (
            _truthy(request.GET.get("bw", ""))
            or str(request.GET.get("mode", "")).lower() in ("bw", "mono", "black", "b&w")
            or str(request.GET.get("color", "")).lower() in ("0", "false", "off")
            or _truthy(request.GET.get("mono", ""))
        )
        template = "expenditures/sheet_pdf_bw.html" if bw else "expenditures/sheet_pdf.html"
        html = render_to_string(template, {"obj": sheet}, request=request)
        if not WEASYPRINT_AVAILABLE:
            return HttpResponse(html)
        pdf = HTML(string=html, base_url=request.build_absolute_uri("/")).write_pdf(
            stylesheets=[CSS(string="@page { size: A4; margin: 18mm 16mm 20mm 16mm; }")]
        )
        filename = f'expense_sheet_{sheet.id}{"_bw" if bw else ""}.pdf'
        resp = HttpResponse(pdf, content_type="application/pdf")
        resp["Content-Disposition"] = f'inline; filename="{filename}"'
        return resp

# ══════════════════════════════════════
# 5) Daily consumption list (with rich filters + CSV)
# ══════════════════════════════════════
class DailyConsumptionListView(LoginRequiredMixin, LowStockMixin, HTMXPartialMixin, ListView):
    model = DailyConsumption
    template_name = "expenditures/dailyconsumption_list.html"
    context_object_name = "rows"
    paginate_by = 50

    def _base(self):
        return (
            super()
            .get_queryset()
            .select_related("processed_product__source_product", "seasonal_product")
            .order_by("-date", "-id")
        )

    def get_queryset(self):
        qs = self._base()
        g = self.request.GET
        kind = (g.get("kind") or "").strip()
        if kind == "processed":
            qs = qs.filter(processed_product__isnull=False)
        elif kind == "raw":
            qs = qs.filter(seasonal_product__isnull=False)
        tag = (g.get("item") or "").strip()
        if tag and ":" in tag:
            k, _id = tag.split(":", 1)
            if k == "p":
                qs = qs.filter(processed_product_id=_id)
            elif k == "s":
                qs = qs.filter(seasonal_product_id=_id)
        if d1 := g.get("start"):
            qs = qs.filter(date__gte=d1)
        if d2 := g.get("end"):
            qs = qs.filter(date__lte=d2)
        if q := (g.get("q") or "").strip():
            qs = qs.filter(
                Q(processed_product__name__icontains=q)
                | Q(seasonal_product__name__icontains=q)
                | Q(remarks__icontains=q)
            )
        return qs

    def get(self, request, *args, **kwargs):
        if request.GET.get("export") == "csv":
            import csv
            resp = HttpResponse(content_type="text/csv")
            resp["Content-Disposition"] = 'attachment; filename="daily_consumption.csv"'
            w = csv.writer(resp)
            w.writerow(["Date", "Kind", "Item", "Qty", "Unit", "Recorded by", "Remarks"])
            for r in self.get_queryset():
                kind = "Processed" if r.processed_product_id else "Raw"
                name = r.display_name
                unit = r.unit
                who = (
                    getattr(r.recorded_by, "get_full_name", lambda: "")()
                    or getattr(r.recorded_by, "username", "")
                    or ""
                )
                w.writerow(
                    [
                        r.date,
                        kind,
                        name,
                        f"{r.quantity_used:.2f}",
                        unit,
                        who,
                        (r.remarks or "").replace("\n", " "),
                    ]
                )
            return resp
        return super().get(request, *args, **kwargs)




# =============================================================================
# SEASONAL PRODUCTS (RAW)
# =============================================================================
class SeasonalProductListView(LoginRequiredMixin, LowStockMixin, HTMXPartialMixin, ListView):
    model = SeasonalProduct
    template_name = "expenditures/seasonalproduct_list.html"
    context_object_name = "rows"
    paginate_by = 40

    ORDERING = {
        "name": "name",
        "-name": "-name",
        "bags": "bags_total",
        "-bags": "-bags_total",
        "kg": "kg_total",
        "-kg": "-kg_total",
        "proc": "kg_processed",
        "-proc": "-kg_processed",
        "cons": "kg_consumed_raw",
        "-cons": "-kg_consumed_raw",
        "remain": "kg_remaining",
        "-remain": "-kg_remaining",
        "price": "latest_price",
        "-price": "-latest_price",
        "avg": "avg_price",
        "-avg": "-avg_price",
    }

    def get_paginate_by(self, queryset):
        per = self.request.GET.get("per")
        try:
            per_i = int(per) if per is not None else None
            if per_i and 10 <= per_i <= 200:
                return per_i
        except (TypeError, ValueError):
            pass
        return self.paginate_by

    def _base(self):
        latest_price_sq = Subquery(
            SeasonalPurchase.objects.filter(product=OuterRef("pk"))
            .order_by("-date", "-id")
            .values("price_per_unit")[:1],
            output_field=DEC,
        )

        # ✅ bags as integer (count)
        bags_sum = Coalesce(
            Sum("purchases__bags_count", output_field=IntegerField()),
            Value(0, output_field=IntegerField()),
            output_field=IntegerField(),
        )

        kg_total = Coalesce(Sum("purchases__quantity", output_field=DEC), ZERO_VAL)
        kg_processed = Coalesce(Sum("purchases__batches__input_quantity", output_field=DEC), ZERO_VAL)
        kg_cons_raw = Coalesce(Sum("daily_raw_consumptions__quantity_used", output_field=DEC), ZERO_VAL)

        return (
            SeasonalProduct.objects.only("id", "name", "unit", "processable")
            .annotate(
                bags_total=bags_sum,  # ✅ integer
                kg_total=kg_total,
                kg_processed=kg_processed,
                kg_consumed_raw=kg_cons_raw,
            )
            .annotate(
                kg_remaining=ExpressionWrapper(
                    F("kg_total") - F("kg_processed") - F("kg_consumed_raw"),
                    output_field=DEC,
                ),
                latest_price=latest_price_sq,
                avg_price=Coalesce(Avg("purchases__price_per_unit", output_field=DEC), ZERO_VAL),
            )
        )

    def get_queryset(self):
        qs = self._base()

        q = (self.request.GET.get("q") or "").strip()
        if q:
            qs = qs.filter(Q(name__icontains=q) | Q(unit__icontains=q))

        proc = self.request.GET.get("processable")
        if proc == "yes":
            qs = qs.filter(processable=True)
        elif proc == "no":
            qs = qs.filter(processable=False)

        # ✅ empty filter (stable)
        if self.request.GET.get("empty") == "1":
            qs = qs.filter(bags_total=0, kg_total=Decimal("0.00"))

        g = self.request.GET
        if g.get("min_avg"):
            qs = qs.filter(avg_price__gte=g.get("min_avg"))
        if g.get("max_avg"):
            qs = qs.filter(avg_price__lte=g.get("max_avg"))
        if g.get("min_rem"):
            try:
                v = Decimal(g.get("min_rem"))
                qs = qs.filter(kg_remaining__lte=v)
            except Exception:
                pass

        order = self.ORDERING.get(self.request.GET.get("order") or "name", "name")
        return qs.order_by(order, "name")

    def get_context_data(self, **kw):
        ctx = super().get_context_data(**kw)
        qs = self.get_queryset()

        ctx.update(
            q=self.request.GET.get("q", ""),
            current_order=self.request.GET.get("order", "name"),
            current_processable=self.request.GET.get("processable", ""),
            per=self.get_paginate_by(qs),
            totals={
                # bags_total is integer now
                "bags": qs.aggregate(t=Coalesce(Sum("bags_total"), Value(0, output_field=IntegerField())))["t"],
                "kg": qs.aggregate(t=Coalesce(Sum("kg_total", output_field=DEC), ZERO_VAL))["t"],
                "processed": qs.aggregate(t=Coalesce(Sum("kg_processed", output_field=DEC), ZERO_VAL))["t"],
                "cons_raw": qs.aggregate(t=Coalesce(Sum("kg_consumed_raw", output_field=DEC), ZERO_VAL))["t"],
                "remaining": qs.aggregate(t=Coalesce(Sum("kg_remaining", output_field=DEC), ZERO_VAL))["t"],
            },
        )
        return ctx

    def get(self, request, *args, **kwargs):
        if request.GET.get("export") == "csv":
            import csv
            qs = self.get_queryset()
            resp = HttpResponse(content_type="text/csv")
            resp["Content-Disposition"] = 'attachment; filename="seasonal_products.csv"'
            w = csv.writer(resp)
            w.writerow(
                [
                    "Product",
                    "Unit",
                    "Processable",
                    "Bags total",
                    "Kg total",
                    "Kg processed",
                    "Kg raw consumed",
                    "Kg remaining",
                    "Latest price/unit",
                    "Avg price/unit",
                ]
            )
            for r in qs:
                w.writerow(
                    [
                        r.name,
                        r.unit,
                        ("yes" if r.processable else "no"),
                        int(r.bags_total or 0),  # ✅ integer
                        f"{float(r.kg_total or 0):.3f}",
                        f"{float(r.kg_processed or 0):.3f}",
                        f"{float(r.kg_consumed_raw or 0):.3f}",
                        f"{float(r.kg_remaining or 0):.3f}",
                        f"{float(r.latest_price or 0):.0f}",
                        f"{float(r.avg_price or 0):.0f}",
                    ]
                )
            return resp
        return super().get(request, *args, **kwargs)


class SeasonalProductCreateView(LoginRequiredMixin, SuccessMessageMixin, CreateView):
    model = SeasonalProduct
    form_class = SeasonalProductForm
    template_name = "expenditures/seasonalproduct_form.html"
    success_url = reverse_lazy("seasonalproduct_list")
    success_message = "Seasonal product added."

class SeasonalProductUpdateView(SeasonalProductCreateView, UpdateView):
    success_message = "Seasonal product updated."

class SeasonalProductDeleteView(LoginRequiredMixin, SuccessMessageMixin, DeleteView):
    model = SeasonalProduct
    template_name = "expenditures/seasonal/product_confirm_delete.html"
    success_url = reverse_lazy("seasonalproduct_list")
    success_message = "Seasonal product deleted."





# ══════════════════════════════════════
# 6) Inventory (Seasonal / Processed)


class SeasonalPurchaseListView(LoginRequiredMixin, LowStockMixin, HTMXPartialMixin, ListView):
    model = SeasonalPurchase
    template_name = "expenditures/seasonalpurchase_list.html"
    context_object_name = "rows"
    paginate_by = 50

    def get_paginate_by(self, queryset):
        per = self.request.GET.get("per")
        if per and per.isdigit():
            p = int(per)
            if p in (25, 50, 100, 200):
                return p
        return self.paginate_by

    def base_qs(self):
        # ✅ bag_weight effective (bag_weight OR product default OR 0.000)
        bag_weight_eff_expr = Coalesce(
            F("bag_weight"),
            F("product__default_bag_weight_kg"),
            ZERO_DB,
        )

        return (
            super()
            .get_queryset()
            .select_related("product", "budget")
            .annotate(
                processed_kg=Coalesce(Sum("batches__input_quantity", output_field=DEC_DB), ZERO_DB),
                qty_kg=Coalesce(Cast(F("quantity"), output_field=DEC_DB), ZERO_DB),
            )
            .annotate(
                remaining_kg=ExpressionWrapper(F("qty_kg") - F("processed_kg"), output_field=DEC_DB),
                bag_weight_eff=bag_weight_eff_expr,  # ✅ annotation name halali
                month=TruncMonth("date"),
            )
            .annotate(
                remaining_bags=Case(
                    When(
                        bag_weight_eff__gt=Decimal("0.000"),
                        then=ExpressionWrapper(
                            F("remaining_kg") / F("bag_weight_eff"),
                            output_field=DEC_DB,
                        ),
                    ),
                    default=Value(None, output_field=DEC_DB),
                    output_field=DEC_DB,
                ),
                status_str=Case(
                    When(remaining_kg__gte=F("qty_kg"), then=Value("unprocessed")),
                    When(remaining_kg__lte=ZERO_DB, then=Value("processed")),
                    default=Value("partial"),
                    output_field=CharField(),
                ),
            )
        )

    def get_queryset(self):
        qs = self.base_qs().order_by("-month", "-date", "-id")
        g = self.request.GET

        if p := (g.get("product") or "").strip():
            qs = qs.filter(product_id=p)

        if b := (g.get("budget") or "").strip():
            qs = qs.filter(budget_id=b)

        proc = (g.get("processable") or "").strip().lower()
        if proc == "yes":
            qs = qs.filter(product__processable=True)
        elif proc == "no":
            qs = qs.filter(product__processable=False)

        status = (g.get("status") or "").strip()
        if status and status != "all":
            if status in ("unprocessed", "partial", "processed"):
                qs = qs.filter(status_str=status)

        if d_from := (g.get("from") or "").strip():
            qs = qs.filter(date__gte=d_from)

        if d_to := (g.get("to") or "").strip():
            qs = qs.filter(date__lte=d_to)

        if q := (g.get("q") or "").strip():
            qs = qs.filter(Q(product__name__icontains=q) | Q(budget__name__icontains=q))

        return qs

    def get(self, request, *args, **kwargs):
        if request.GET.get("export") == "csv":
            import csv

            qs = self.get_queryset()
            resp = HttpResponse(content_type="text/csv")
            resp["Content-Disposition"] = 'attachment; filename="seasonal_purchases.csv"'
            w = csv.writer(resp)
            w.writerow(
                [
                    "Date",
                    "Product",
                    "Processable",
                    "Purchase unit",
                    "Bags count",
                    "Bag weight eff (kg)",
                    "Quantity (kg)",
                    "Processed (kg)",
                    "Remaining (kg)",
                    "Remaining (bags est)",
                    "Price basis",
                    "Price/unit",
                    "Total",
                    "Budget",
                    "Status",
                ]
            )
            for r in qs:
                w.writerow(
                    [
                        r.date,
                        getattr(r.product, "name", ""),
                        "yes" if getattr(r.product, "processable", False) else "no",
                        getattr(r, "purchase_unit", ""),
                        int(getattr(r, "bags_count", 0) or 0),
                        f"{float(getattr(r, 'bag_weight_eff', 0) or 0):.3f}",
                        f"{float(getattr(r, 'qty_kg', 0) or 0):.3f}",
                        f"{float(getattr(r, 'processed_kg', 0) or 0):.3f}",
                        f"{float(getattr(r, 'remaining_kg', 0) or 0):.3f}",
                        (
                            f"{float(getattr(r, 'remaining_bags', 0) or 0):.3f}"
                            if getattr(r, "remaining_bags", None) is not None
                            else ""
                        ),
                        getattr(r, "price_basis", ""),
                        f"{float(getattr(r, 'price_per_unit', 0) or 0):.0f}",
                        f"{float(getattr(r, 'total_cost', 0) or 0):.0f}",
                        getattr(r.budget, "name", "") if getattr(r, "budget_id", None) else "",
                        getattr(r, "status_str", ""),
                    ]
                )
            return resp

        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kw):
        ctx = super().get_context_data(**kw)
        qs = self.get_queryset()

        ctx["products"] = SeasonalProduct.objects.order_by("name")
        ctx["budgets"] = Budget.objects.order_by("name")

        ctx["totals"] = {
            "spent": qs.aggregate(t=Coalesce(Sum("total_cost", output_field=DEC), ZERO_VAL))["t"],
            "bags": qs.aggregate(t=Coalesce(Sum("bags_count", output_field=IntegerField()), 0))["t"],
            "qty_kg": qs.aggregate(t=Coalesce(Sum("qty_kg", output_field=DEC_DB), ZERO_DB))["t"],
            "used_kg": qs.aggregate(t=Coalesce(Sum("processed_kg", output_field=DEC_DB), ZERO_DB))["t"],
            "balance_kg": qs.aggregate(t=Coalesce(Sum("remaining_kg", output_field=DEC_DB), ZERO_DB))["t"],
        }

        ctx["filters"] = {
            "q": self.request.GET.get("q", ""),
            "product": self.request.GET.get("product", ""),
            "budget": self.request.GET.get("budget", ""),
            "processable": self.request.GET.get("processable", ""),
            "status": self.request.GET.get("status", "all") or "all",
            "from": self.request.GET.get("from", ""),
            "to": self.request.GET.get("to", ""),
            "per": str(self.get_paginate_by(None)),
        }

        q = self.request.GET.copy()
        q.pop("page", None)
        ctx["qstring"] = q.urlencode()
        ctx["per_choices"] = [25, 50, 100, 200]
        return ctx

class SeasonalPurchaseInlineProductMixin:
    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["product_quick_form"] = SeasonalProductQuickForm()
        ctx["product_quick_url"] = reverse("seasonalproduct_quick_create")
        return ctx

    


class SeasonalPurchaseCreateView(
    SeasonalPurchaseInlineProductMixin,
    LoginRequiredMixin,
    SuccessMessageMixin,
    _SeasonalPurchaseSaveMixin,
    CreateView,
):
    model = SeasonalPurchase
    form_class = SeasonalPurchaseForm
    template_name = "expenditures/seasonalpurchase_form.html"
    success_url = reverse_lazy("seasonalpurchase_list")
    success_message = "Purchase recorded."

    def get_initial(self):
        init = super().get_initial()
        if pid := self.request.GET.get("product"):
            init["product"] = pid
        if bid := self.request.GET.get("budget"):
            init["budget"] = bid
        return init

    def get_success_url(self):
        next_url = self.request.POST.get("next") or self.request.GET.get("next")
        if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={self.request.get_host()}):
            return next_url
        return super().get_success_url()

    def form_invalid(self, form):
        messages.error(self.request, "Imeshindikana kusave. Tafadhali kagua sehemu zenye makosa.")
        return super().form_invalid(form)

    @transaction.atomic
    def form_valid(self, form):
        try:
            self.object = form.save(commit=False)
            self._prepare_object_before_save(self.object)
            self.object.save()
            if hasattr(form, "save_m2m"):
                form.save_m2m()
        except ValidationError as e:
            msg = "; ".join(getattr(e, "messages", [str(e)]))
            form.add_error(None, msg)
            return self.form_invalid(form)

        messages.success(self.request, self.success_message)
        return HttpResponseRedirect(self.get_success_url())
    
    



class SeasonalPurchaseUpdateView(
    SeasonalPurchaseInlineProductMixin,
    LoginRequiredMixin,
    SuccessMessageMixin,
    _SeasonalPurchaseSaveMixin,
    UpdateView,
):
    model = SeasonalPurchase
    form_class = SeasonalPurchaseForm
    template_name = "expenditures/seasonalpurchase_form.html"
    success_url = reverse_lazy("seasonalpurchase_list")
    success_message = "Purchase updated."

    def get_initial(self):
        init = super().get_initial()
        if pid := self.request.GET.get("product"):
            init.setdefault("product", pid)
        if bid := self.request.GET.get("budget"):
            init.setdefault("budget", bid)
        return init

    def get_success_url(self):
        next_url = self.request.POST.get("next") or self.request.GET.get("next")
        if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={self.request.get_host()}):
            return next_url
        return super().get_success_url()

    def form_invalid(self, form):
        messages.error(self.request, "Imeshindikana kusave. Tafadhali kagua sehemu zenye makosa.")
        return super().form_invalid(form)

    @transaction.atomic
    def form_valid(self, form):
        try:
            self.object = form.save(commit=False)
            self._prepare_object_before_save(self.object)
            self.object.save()
            if hasattr(form, "save_m2m"):
                form.save_m2m()
        except ValidationError as e:
            msg = "; ".join(getattr(e, "messages", [str(e)]))
            form.add_error(None, msg)
            return self.form_invalid(form)

        messages.success(self.request, self.success_message)
        return HttpResponseRedirect(self.get_success_url())
    
    
    

class SeasonalPurchaseDeleteView(LoginRequiredMixin, SuccessMessageMixin, DeleteView):
    model = SeasonalPurchase
    template_name = "expenditures/seasonal/purchase_confirm_delete.html"
    success_url = reverse_lazy("seasonalpurchase_list")
    success_message = "Purchase deleted."

class SeasonalProductPrintView(SeasonalProductListView):
    template_name = "expenditures/seasonal/product_list_print.html"
    paginate_by = None

class SeasonalPurchasePrintView(LoginRequiredMixin, TemplateView):
    template_name = "expenditures/seasonal/purchase_print.html"

    def _base_qs(self):
        bw_eff = Coalesce(F("bag_weight"), F("product__default_bag_weight_kg"), ZERO_DB)
        return (
            SeasonalPurchase.objects.select_related("product", "budget")
            .annotate(
                processed_kg=Coalesce(Sum("batches__input_quantity", output_field=DEC_DB), ZERO_DB),
                qty_kg=Coalesce(Cast(F("quantity"), output_field=DEC_DB), ZERO_DB),
            )
            .annotate(
                remaining_kg=ExpressionWrapper(F("qty_kg") - F("processed_kg"), output_field=DEC_DB),
                bag_weight_eff=bw_eff,
                remaining_bags=Case(
                    When(bw_eff__gt=0, then=ExpressionWrapper(F("remaining_kg") / bw_eff, output_field=DEC_DB)),
                    default=Value(None, output_field=DEC_DB),
                    output_field=DEC_DB,
                ),
                month=TruncMonth("date"),
                status_str=Case(
                    When(remaining_kg__gte=F("qty_kg"), then=Value("unprocessed")),
                    When(remaining_kg__lte=ZERO_DB, then=Value("processed")),
                    default=Value("partial"),
                    output_field=CharField(),
                ),
            )
        )

    def _filtered(self):
        qs = self._base_qs()
        g = self.request.GET
        if p := g.get("product"):
            qs = qs.filter(product_id=p)
        if b := g.get("budget"):
            qs = qs.filter(budget_id=b)
        if s := g.get("status"):
            if s in ("unprocessed", "processed", "partial"):
                qs = qs.filter(status_str=s)
        if d_from := g.get("from"):
            qs = qs.filter(date__gte=d_from)
        if d_to := g.get("to"):
            qs = qs.filter(date__lte=d_to)
        return qs.order_by("-month", "-date", "-id")

    def get_context_data(self, **kw):
        ctx = super().get_context_data(**kw)
        qs = self._filtered()
        product_obj = SeasonalProduct.objects.filter(pk=self.request.GET.get("product")).first()
        budget_obj = Budget.objects.filter(pk=self.request.GET.get("budget")).first()
        ctx.update(
            rows=qs,
            totals={
                "spent": qs.aggregate(t=Coalesce(Sum("total_cost", output_field=DEC), ZERO_VAL))["t"],
                "bags": qs.aggregate(t=Coalesce(Sum("bags_count", output_field=IntegerField()), 0))["t"],
                "qty_kg": qs.aggregate(t=Coalesce(Sum("qty_kg", output_field=DEC_DB), ZERO_DB))["t"],
                "used_kg": qs.aggregate(t=Coalesce(Sum("processed_kg", output_field=DEC_DB), ZERO_DB))["t"],
                "balance_kg": qs.aggregate(t=Coalesce(Sum("remaining_kg", output_field=DEC_DB), ZERO_DB))["t"],
            },
            filters={
                "product": product_obj.name if product_obj else "All products",
                "budget": budget_obj.name if budget_obj else "All budgets",
                "status": (self.request.GET.get("status") or "Any status").replace("_", " ").title(),
                "from": self.request.GET.get("from", "—"),
                "to": self.request.GET.get("to", "—"),
            },
            printed_at=timezone.localtime(),
        )
        return ctx

class SeasonalProductQuickCreateView(LoginRequiredMixin, View):
    http_method_names = ["post"]
    def post(self, request, *args, **kwargs):
        name = (request.POST.get("name") or "").strip()
        unit = (request.POST.get("unit") or "kg").strip() or "kg"
        processable_raw = (request.POST.get("processable") or "").lower()
        processable = processable_raw in ("1", "true", "t", "yes", "y", "on")
        default_bag_weight_kg = (request.POST.get("default_bag_weight_kg") or "").strip()
        try:
            default_bag_weight_kg_val = Decimal(default_bag_weight_kg) if default_bag_weight_kg else None
            if default_bag_weight_kg_val is not None and default_bag_weight_kg_val <= 0:
                default_bag_weight_kg_val = None
        except Exception:
            default_bag_weight_kg_val = None
        if not name:
            return JsonResponse({"ok": False, "error": "Weka jina la zao."}, status=400)
        try:
            obj, created = SeasonalProduct.objects.get_or_create(
                name=name,
                defaults={"unit": unit, "processable": processable, "default_bag_weight_kg": default_bag_weight_kg_val},
            )
            if not created:
                changed = False
                if unit and obj.unit != unit:
                    obj.unit = unit
                    changed = True
                if obj.processable != processable:
                    obj.processable = processable
                    changed = True
                if default_bag_weight_kg_val and not getattr(obj, "default_bag_weight_kg", None):
                    obj.default_bag_weight_kg = default_bag_weight_kg_val
                    changed = True
                if changed:
                    obj.save(update_fields=["unit", "processable", "default_bag_weight_kg"])
        except Exception:
            return JsonResponse({"ok": False, "error": "Imeshindikana kuunda zao. Tafadhali jaribu tena."}, status=400)
        return JsonResponse(
            {
                "ok": True,
                "id": obj.pk,
                "name": obj.name,
                "unit": obj.unit,
                "processable": obj.processable,
                "default_bag_weight_kg": str(getattr(obj, "default_bag_weight_kg", "") or ""),
                "created": created,
                "message": "Zao limeongezwa." if created else "Zao tayari lipo (limechaguliwa).",
            }
        )

class ProcessedProductListView(LoginRequiredMixin, LowStockMixin, HTMXPartialMixin, ListView):
    model = ProcessedProduct
    template_name = "expenditures/processedproduct_list.html"
    context_object_name = "rows"

    def get_queryset(self):
        return (
            super()
            .get_queryset()
            .annotate(
                produced_sum=Coalesce(Sum("batches__output_quantity", output_field=DEC), ZERO_VAL),
                consumed_sum=Coalesce(Sum("daily_consumptions__quantity_used", output_field=DEC), ZERO_VAL),
            )
            .annotate(balance_sum=ExpressionWrapper(F("produced_sum") - F("consumed_sum"), output_field=DEC))
            .order_by("name")
        )

class ProcessedProductCreateView(LoginRequiredMixin, SuccessMessageMixin, CreateView):
    model = ProcessedProduct
    form_class = ProcessedProductForm
    template_name = "expenditures/processedproduct_form.html"
    success_url = reverse_lazy("processedproduct_list")
    success_message = "Processed product added."

class ProcessedProductUpdateView(ProcessedProductCreateView, UpdateView):
    success_message = "Processed product updated."

class ProcessedProductDeleteView(LoginRequiredMixin, SuccessMessageMixin, DeleteView):
    model = ProcessedProduct
    template_name = "expenditures/processedproduct_confirm_delete.html"
    success_url = reverse_lazy("processedproduct_list")
    success_message = "Processed product deleted."


class ProcessedInventoryView(LoginRequiredMixin, LowStockMixin, HTMXPartialMixin, ListView):
    """
    Legacy URL name: processed_inventory
    ✅ Inaonyesha Processed Products list (sio inventory dashboard).
    """
    model = ProcessedProduct
    template_name = "expenditures/processedproduct_list.html"
    context_object_name = "rows"
    paginate_by = 50

    def get_queryset(self):
        return (
            ProcessedProduct.objects.select_related("source_product")
            .annotate(
                produced_sum=Coalesce(Sum("batches__output_quantity", output_field=DEC), ZERO_VAL),
                consumed_sum=Coalesce(Sum("daily_consumptions__quantity_used", output_field=DEC), ZERO_VAL),
            )
            .annotate(
                balance_sum=ExpressionWrapper(F("produced_sum") - F("consumed_sum"), output_field=DEC)
            )
            .order_by("name")
        )

class StockDashboardView(LoginRequiredMixin, LowStockMixin, TemplateView):
    template_name = "expenditures/stock_dashboard.html"

    def get_context_data(self, **kw):
        ctx = super().get_context_data(**kw)
        q = (self.request.GET.get("q") or "").strip()
        payload = build_stock_dashboard_payload(q=q)
        ctx.update(
            processed_rows=payload.processed_rows,
            raw_rows=payload.raw_rows,
            today=payload.today,
            q=payload.q,
            low_raw_count=payload.low_raw_count,
            low_processed_count=payload.low_processed_count,
            total_raw_items=payload.total_raw_items,
            total_processed_items=payload.total_processed_items,
            total_raw_kg=payload.total_raw_kg,
            total_processed_kg=payload.total_processed_kg,
        )
        return ctx

class ProcessingBatchListView(LoginRequiredMixin, HTMXPartialMixin, ListView):
    model = ProcessingBatch
    template_name = "expenditures/processingbatch_list.html"
    context_object_name = "rows"
    paginate_by = 50

    def get_queryset(self):
        qs = (
            super()
            .get_queryset()
            .select_related("source_purchase", "processed_product", "source_purchase__product")
            .order_by("-date", "-id")
        )
        if p := self.request.GET.get("product"):
            qs = qs.filter(processed_product_id=p)
        return qs

class ProcessingBatchCreateView(LoginRequiredMixin, SuccessMessageMixin, CreateView):
    model = ProcessingBatch
    form_class = ProcessingBatchForm
    template_name = "expenditures/processingbatch_form.html"
    success_url = reverse_lazy("processed_inventory")
    success_message = "Processing batch recorded."

    def _product(self):
        pid = self.kwargs.get("product_id") or self.request.GET.get("product")
        return SeasonalProduct.objects.filter(pk=pid).first() if pid else None

    def get_form(self, *a, **kw):
        form = super().get_form(*a, **kw)
        p = self._product()
        if p:
            qs = (
                SeasonalPurchase.objects.select_related("product")
                .filter(product=p, product__processable=True)
                .annotate(
                    used_kg=Coalesce(Sum("batches__input_quantity", output_field=DEC_DB), ZERO_DB),
                    qty_kg=Coalesce(Cast(F("quantity"), output_field=DEC_DB), ZERO_DB),
                )
                .annotate(rem_kg=ExpressionWrapper(F("qty_kg") - F("used_kg"), output_field=DEC_DB))
                .filter(rem_kg__gt=ZERO_DB)
                .order_by("-date", "-id")
            )
            form.fields["source_purchase"].queryset = qs
            form.fields["processed_product"].queryset = ProcessedProduct.objects.filter(source_product=p).order_by("name")
        return form

    def get_initial(self):
        init = super().get_initial()
        p = self._product()
        if not p:
            return init
        purchase = (
            SeasonalPurchase.objects.filter(product=p, product__processable=True)
            .annotate(
                used_kg=Coalesce(Sum("batches__input_quantity", output_field=DEC_DB), ZERO_DB),
                qty_kg=Coalesce(Cast(F("quantity"), output_field=DEC_DB), ZERO_DB),
            )
            .annotate(rem_kg=ExpressionWrapper(F("qty_kg") - F("used_kg"), output_field=DEC_DB))
            .filter(rem_kg__gt=ZERO_DB)
            .order_by("date", "id")
            .first()
        )
        output = ProcessedProduct.objects.filter(source_product=p).order_by("name").first()
        if purchase:
            init["source_purchase"] = purchase.pk
        if output:
            init["processed_product"] = output.pk
        init.setdefault("input_unit", Unit.KG)
        init.setdefault("output_unit", Unit.KG)
        return init

class ProcessingBatchUpdateView(LoginRequiredMixin, SuccessMessageMixin, UpdateView):
    model = ProcessingBatch
    form_class = ProcessingBatchForm
    template_name = "expenditures/processingbatch_form.html"
    success_url = reverse_lazy("processingbatch_list")
    success_message = "Processing batch updated."

class ProcessingBatchDeleteView(LoginRequiredMixin, SuccessMessageMixin, DeleteView):
    model = ProcessingBatch
    template_name = "expenditures/processingbatch_confirm_delete.html"
    success_url = reverse_lazy("processingbatch_list")
    success_message = "Processing batch deleted."

# ══════════════════════════════════════
# 8) Kitchen Hub – sheets + inline lines + approvals
# ══════════════════════════════════════
class KitchenPurchaseSheetListView(LoginRequiredMixin, LowStockMixin, HTMXPartialMixin, ListView):
    model = KitchenPurchaseSheet
    template_name = "expenditures/kitchen/sheet_list.html"
    context_object_name = "rows"
    paginate_by = 40

    def _clean_dates(self):
        d1 = self.request.GET.get("start") or ""
        d2 = self.request.GET.get("end") or ""
        def parse(s: str):
            if not s:
                return None
            try:
                return timezone.datetime.fromisoformat(s).date()
            except Exception:
                return None
        p1, p2 = parse(d1), parse(d2)
        return (p1.isoformat() if p1 else ""), (p2.isoformat() if p2 else "")

    def _filters(self):
        b = (self.request.GET.get("budget") or "").strip()
        s = (self.request.GET.get("status") or "").strip()
        q = (self.request.GET.get("q") or "").strip()
        d1, d2 = self._clean_dates()
        return {"budget": b, "status": s, "start": d1, "end": d2, "q": q}

    def get_paginate_by(self, queryset):
        per = self.request.GET.get("per")
        allowed = {12, 24, 40, 60, 100}
        return int(per) if (per and per.isdigit() and int(per) in allowed) else self.paginate_by

    def _base_qs(self):
        return (
            KitchenPurchaseSheet.objects.select_related("budget", "created_by", "approved_by")
            .annotate(
                lines_count=Count("lines"),
                total_spent=Coalesce(Sum("lines__total_cost", output_field=DECIMAL), ZERO_VAL, output_field=DECIMAL),
            )
        )

    def _apply_filters(self, qs, *, include_status=True):
        f = self._filters()
        if f["budget"]:
            qs = qs.filter(budget_id=f["budget"])
        if f["start"]:
            qs = qs.filter(date__gte=f["start"])
        if f["end"]:
            qs = qs.filter(date__lte=f["end"])
        if include_status and f["status"]:
            qs = qs.filter(status=f["status"])
        if f["q"]:
            qs = qs.filter(Q(notes__icontains=f["q"]) | Q(lines__item_name__icontains=f["q"])).distinct()
        return qs

    def _ordering(self):
        o = (self.request.GET.get("o") or "date_desc").lower()
        mapping = {
            "date_desc": ("-date", "-id"),
            "date_asc": ("date", "id"),
            "amount_desc": ("-total_spent", "-date", "-id"),
            "amount_asc": ("total_spent", "-date", "-id"),
            "lines_desc": ("-lines_count", "-date", "-id"),
            "lines_asc": ("lines_count", "-date", "-id"),
        }
        return mapping.get(o, mapping["date_desc"])

    def get_queryset(self):
        return self._apply_filters(self._base_qs()).order_by(*self._ordering())

    def _facet_status_counts(self):
        qs = self._apply_filters(self._base_qs(), include_status=False)
        raw = qs.values("status").annotate(c=Count("id"))
        base = {
            SheetStatus.DRAFT: 0,
            SheetStatus.SUBMITTED: 0,
            SheetStatus.APPROVED: 0,
            SheetStatus.REJECTED: 0,
            SheetStatus.PURCHASED: 0,
        }
        for r in raw:
            base[r["status"]] = r["c"]
        return base

    def _totals_for(self, qs):
        total_spent = KitchenPurchaseLine.objects.filter(sheet__in=qs).aggregate(
            t=Coalesce(Sum("total_cost", output_field=DECIMAL), ZERO_VAL, output_field=DECIMAL)
        )["t"]
        total_items = KitchenPurchaseLine.objects.filter(sheet__in=qs).aggregate(
            c=Coalesce(Sum("quantity", output_field=DECIMAL), ZERO_VAL, output_field=DECIMAL)
        )["c"]
        return total_spent, total_items

    def get_context_data(self, **kw):
        ctx = super().get_context_data(**kw)
        qs_all = self._apply_filters(self._base_qs())
        status_counts = self._facet_status_counts()
        total_spent, total_items = self._totals_for(qs_all)
        page_qs = ctx["object_list"]
        page_total_spent = sum((row.total_spent or DEC_ZERO) for row in page_qs)
        query = self.request.GET.copy()
        query.pop("page", None)
        print_url = f"{reverse('kitchen_sheet_print')}?{query.urlencode()}"
        f = self._filters()
        ctx.update(
            budgets=Budget.objects.order_by("name"),
            current_env=f["budget"],
            current_status=f["status"],
            filters=f,
            ordering=self.request.GET.get("o", "date_desc"),
            per=self.get_paginate_by(None),
            status_counts=status_counts,
            total_spent=total_spent,
            total_items=total_items,
            page_total_spent=page_total_spent,
            print_url=print_url,
        )
        return ctx


from decimal import Decimal
from django.db.models import Sum, Value, DecimalField
from django.db.models.functions import Coalesce

DECIMAL = DecimalField(max_digits=12, decimal_places=2)
ZERO_VAL = Value(Decimal("0.00"), output_field=DECIMAL)

class KitchenPurchaseSheetDetailView(LoginRequiredMixin, LowStockMixin, DetailView):
    model = KitchenPurchaseSheet
    template_name = "expenditures/kitchen/sheet_detail.html"
    context_object_name = "obj"

    def get_context_data(self, **kw):
        ctx = super().get_context_data(**kw)
        lines = self.object.lines.all()
        total = lines.aggregate(
            t=Coalesce(Sum("total_cost"), ZERO_VAL, output_field=DECIMAL)
        )["t"]
        ctx.update(lines=lines, total=total)
        return ctx

class KitchenPurchaseSheetDeleteView(LoginRequiredMixin, SuccessMessageMixin, DeleteView):
    model = KitchenPurchaseSheet
    template_name = "expenditures/kitchen/sheet_confirm_delete.html"
    success_url = reverse_lazy("kitchen_sheet_list")
    success_message = "Kitchen purchase sheet deleted."



# apps/expenditures/views.py
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.template.loader import render_to_string
from django.utils import timezone
from django.views import View
from django.db.models import Sum
from django.db.models.functions import Coalesce

from weasyprint import HTML

class KitchenPurchaseSheetPDFView(LoginRequiredMixin, LowStockMixin, View):
    def get(self, request, pk):
        obj = get_object_or_404(KitchenPurchaseSheet, pk=pk)
        lines = obj.lines.all()

        total = lines.aggregate(
            t=Coalesce(Sum("total_cost", output_field=DECIMAL), ZERO_VAL)
        )["t"]

        html = render_to_string(
            "expenditures/kitchen/sheet_pdf.html",
            {
                "obj": obj,
                "lines": lines,
                "total": total,
                "now": timezone.now().strftime("%d %b %Y %H:%M"),
            },
            request=request,
        )

        if not WEASYPRINT_AVAILABLE:
            return HttpResponse(html)
        pdf_bytes = HTML(string=html, base_url=request.build_absolute_uri("/")).write_pdf()

        filename = f"kitchen_sheet_{obj.id}.pdf"
        resp = HttpResponse(pdf_bytes, content_type="application/pdf")
        resp["Content-Disposition"] = f'attachment; filename="{filename}"'  # ✅ download
        return resp
    
    
    
    
    
class KitchenPurchaseSheetPrintView(LoginRequiredMixin, TemplateView):
    template_name = "expenditures/kitchen/sheet_list_print.html"

    def _filtered_queryset(self):
        qs = KitchenPurchaseSheet.objects.select_related("budget", "created_by", "approved_by").order_by("-date", "-id")
        g = self.request.GET
        if b := g.get("budget"):
            qs = qs.filter(budget_id=b)
        if d1 := g.get("start"):
            qs = qs.filter(date__gte=d1)
        if d2 := g.get("end"):
            qs = qs.filter(date__lte=d2)
        if s := g.get("status"):
            qs = qs.filter(status=s)
        return qs

    def get_context_data(self, **kw):
        ctx = super().get_context_data(**kw)
        qs = self._filtered_queryset()
        total_spent = KitchenPurchaseLine.objects.filter(sheet__in=qs).aggregate(
            t=Coalesce(Sum("total_cost", output_field=DECIMAL), ZERO_VAL)
        )["t"]
        ctx.update(rows=qs, filters=self.request.GET, total_spent=total_spent, now=timezone.now())
        return ctx



class KitchenDashboardView(LoginRequiredMixin, LowStockMixin, TemplateView):
    template_name = "expenditures/kitchen/kitchen_dashboard.html"

    def get_context_data(self, **kw):
        ctx = super().get_context_data(**kw)
        g = self.request.GET
        year = int(g.get("year") or timezone.localdate().year)
        budget_id = g.get("budget") or None

        lines = KitchenPurchaseLine.objects.select_related("sheet__budget")

        # Current year data
        curr_lines = lines.filter(sheet__date__year=year)
        if budget_id:
            curr_lines = curr_lines.filter(sheet__budget_id=budget_id)

        total_spent = curr_lines.aggregate(t=Coalesce(Sum("total_cost"), ZERO_VAL))["t"] or DEC_ZERO
        sheet_base = KitchenPurchaseSheet.objects.filter(date__year=year)
        if budget_id:
            sheet_base = sheet_base.filter(budget_id=budget_id)
        sheet_count = sheet_base.count()
        line_count = curr_lines.count()
        avg_per_sheet = total_spent / sheet_count if sheet_count else DEC_ZERO

        # Monthly data
        def monthly_data(y):
            rows = curr_lines.filter(sheet__date__year=y) \
                .annotate(month=ExtractMonth("sheet__date")) \
                .values("month") \
                .annotate(total=Coalesce(Sum("total_cost"), ZERO_VAL)) \
                .order_by("month")
            data = [0] * 12
            for r in rows:
                data[r["month"] - 1] = float(r["total"])
            return data

        current_year_data = monthly_data(year)
        previous_year_data = monthly_data(year - 1)

        # Top items & by budget
        top_items = curr_lines.values("item_name") \
            .annotate(lines=Count("id"), total=Sum("total_cost")) \
            .order_by("-total")[:10]

        by_budget = curr_lines.values("sheet__budget__name") \
            .annotate(total=Sum("total_cost")) \
            .order_by("-total")

        # Fixed: use total_spent instead of total_cost
        latest_sheets = (
            KitchenPurchaseSheet.objects.select_related("budget")
                .prefetch_related("lines")
                .filter(date__year=year)
                .annotate(total_spent=Coalesce(Sum("lines__total_cost"), ZERO_VAL))
                .order_by("-date", "-id")[:8]
        )

        ctx.update(
            year=year,
            current_budget=budget_id,
            total_spent=total_spent,
            sheet_count=sheet_count,
            line_count=line_count,
            avg_per_sheet=avg_per_sheet,
            chart_labels=[calendar.month_abbr[i] for i in range(1, 13)],
            current_year_data=current_year_data,
            previous_year_data=previous_year_data,
            top_items=top_items,
            by_budget=by_budget,
            latest_sheets=latest_sheets,
            budgets=Budget.objects.order_by("name"),
            url_sheet_list=reverse("kitchen_sheet_list"),
            url_sheet_new=reverse("kitchen_sheet_create"),
            url_daily_cons=reverse("dailyconsumption_list"),
            url_inventory=reverse("processed_inventory"),
        )
        return ctx


# ══════════════════════════════════════
# 9) Daily Consumption CRUD
# ══════════════════════════════════════
class DailyConsumptionCreateView(LoginRequiredMixin, SuccessMessageMixin, CreateView):
    model = DailyConsumption
    form_class = DailyConsumptionForm
    template_name = "expenditures/dailyconsumption_form.html"
    success_url = reverse_lazy("dailyconsumption_list")
    success_message = "Daily consumption added."

    def get_context_data(self, **kw):
        ctx = super().get_context_data(**kw)
        ctx["products_proc"] = ProcessedProduct.objects.filter(source_product__processable=True).order_by("name")
        ctx["products_raw"] = SeasonalProduct.objects.filter(processable=False).order_by("name")
        return ctx

    def form_valid(self, form):
        form.instance.recorded_by = self.request.user
        return super().form_valid(form)

class DailyConsumptionUpdateView(DailyConsumptionCreateView, UpdateView):
    success_message = "Daily consumption updated."

class DailyConsumptionDeleteView(LoginRequiredMixin, SuccessMessageMixin, DeleteView):
    model = DailyConsumption
    template_name = "expenditures/dailyconsumption_confirm_delete.html"
    success_url = reverse_lazy("dailyconsumption_list")
    success_message = "Daaily consumption deleted."

# ══════════════════════════════════════
# 10) Notification Views
# ══════════════════════════════════════
class NotificationListView(LoginRequiredMixin, ListView):
    model = Notification
    template_name = "expenditures/notifications/list.html"
    context_object_name = "notifications"
    paginate_by = 12

    def get_queryset(self):
        unread_only = self.request.GET.get("state") == "unread"
        read_only = self.request.GET.get("state") == "read"
        summary = notification_summary_for(
            self.request.user,
            unread_only=True if unread_only else False if read_only else None,
        )
        return summary["rows"]

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        summary = notification_summary_for(self.request.user)
        ctx.update(
            unread_count=summary["unread"],
            total_count=summary["total"],
            current_state=(self.request.GET.get("state") or "all"),
        )
        return ctx


class MarkNotificationReadView(LoginRequiredMixin, View):
    def post(self, request, pk):
        notification = get_object_or_404(Notification, pk=pk, user=request.user)
        notification.is_read = True
        notification.save(update_fields=["is_read"])
        return JsonResponse({"status": "ok"})


class MarkAllNotificationsReadView(LoginRequiredMixin, View):
    def post(self, request):
        request.user.notifications.filter(is_read=False).update(is_read=True)
        return JsonResponse({"status": "ok"})
