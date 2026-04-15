from __future__ import annotations

from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import HttpResponseRedirect
from django.urls import reverse, reverse_lazy
from django.utils.http import url_has_allowed_host_and_scheme

from .views import BursorRequiredMixin
from expenditures import views as E

try:
    from expenditures.models import SheetStatus
except Exception:  # pragma: no cover
    SheetStatus = None


def _is_bursor_user(user) -> bool:
    if not getattr(user, "is_authenticated", False):
        return False
    return (
        getattr(user, "bursoruser", None) is not None
        or getattr(user, "is_superuser", False)
        or user.groups.filter(name__in=["Bursor", "Bursar"]).exists()
    )


def _safe_next(request) -> str:
    nxt = (request.POST.get("next") or request.GET.get("next") or "").strip()
    if nxt and url_has_allowed_host_and_scheme(
        url=nxt,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return nxt
    return ""


def bursor_required(func):
    @wraps(func)
    @login_required
    def _wrapped(request, *args, **kwargs):
        if not _is_bursor_user(request.user):
            raise PermissionDenied("Only Bursor users may access this page.")
        return func(request, *args, **kwargs)

    return _wrapped


class PermissionAppRemapMixin:
    """
    Remap PermissionRequiredMixin permission strings from expenditures.* to bursor.*.
    """

    def _remap_perms(self):
        req = getattr(self, "permission_required", None)
        if not req:
            return

        if isinstance(req, str):
            reqs = [req]
        else:
            reqs = list(req)

        self.permission_required = tuple(
            perm.replace("expenditures.", "bursor.")
            if isinstance(perm, str) and perm.startswith("expenditures.")
            else perm
            for perm in reqs
        )

    def dispatch(self, request, *args, **kwargs):
        self._remap_perms()
        return super().dispatch(request, *args, **kwargs)


class BursorExpenditureMixin(PermissionAppRemapMixin, BursorRequiredMixin):
    """
    Bursor area should be gated by BursorRequiredMixin.
    Do not let inherited expenditures PermissionRequiredMixin block valid bursor users.
    """

    def has_permission(self):
        return True


class BursorSuccessUrlMixin:
    success_url_name: str | None = None

    def get_success_url(self):
        nxt = _safe_next(self.request)
        if nxt:
            return nxt
        if self.success_url_name:
            return reverse(self.success_url_name)
        return super().get_success_url()


class BursorBaseSheetFormMixin:
    """
    Fixes base _BaseSheetMixin bug for intent=stay by using explicit bursor route names.
    """
    stay_url_name: str | None = None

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

        if intent == "submit" and SheetStatus is not None and self.object.status == SheetStatus.DRAFT:
            try:
                self.object.submit(self.request.user)
                messages.success(self.request, "Sheet submitted for approval.")
            except ValidationError as e:
                messages.error(self.request, str(e))
        else:
            messages.success(self.request, getattr(self, "success_message", "Saved."))

        if intent == "stay" and self.stay_url_name:
            return HttpResponseRedirect(reverse(self.stay_url_name, args=[self.object.pk]))

        return HttpResponseRedirect(self.get_success_url())


# =========================================================
# Dashboard
# =========================================================
class ExpenditureDashboardView(BursorExpenditureMixin, E.ExpenditureDashboardView):
    template_name = "bursor/expenditures/dashboard.html"


class StockDashboardView(BursorExpenditureMixin, E.StockDashboardView):
    template_name = "bursor/expenditures/stock_dashboard.html"


class KitchenDashboardView(BursorExpenditureMixin, E.KitchenDashboardView):
    template_name = "bursor/expenditures/kitchen/kitchen_dashboard.html"

    def get_context_data(self, **kw):
        ctx = super().get_context_data(**kw)
        ctx["url_sheet_list"] = reverse("bursor:bursor_kitchen_sheet_list")
        ctx["url_sheet_new"] = reverse("bursor:bursor_kitchen_sheet_create")
        ctx["url_daily_cons"] = reverse("bursor:bursor_dailyconsumption_list")
        ctx["url_inventory"] = reverse("bursor:bursor_processed_inventory")
        return ctx


# =========================================================
# Budget Lines
# =========================================================
class BudgetLineListView(BursorExpenditureMixin, E.BudgetLineListView):
    template_name = "bursor/expenditures/budgetline_list.html"


class BudgetLineCreateView(BursorSuccessUrlMixin, BursorExpenditureMixin, E.BudgetLineCreateView):
    template_name = "bursor/expenditures/budgetline_form.html"
    success_url_name = "bursor:bursor_budgetline_list"


class BudgetLineUpdateView(BursorSuccessUrlMixin, BursorExpenditureMixin, E.BudgetLineUpdateView):
    template_name = "bursor/expenditures/budgetline_form.html"
    success_url_name = "bursor:bursor_budgetline_list"


class BudgetLineDeleteView(BursorSuccessUrlMixin, BursorExpenditureMixin, E.BudgetLineDeleteView):
    template_name = "bursor/expenditures/budgetline_confirm_delete.html"
    success_url_name = "bursor:bursor_budgetline_list"


@bursor_required
def budgetline_quick_create(request, *args, **kwargs):
    return E.BudgetLineQuickCreateView.as_view()(request, *args, **kwargs)


# =========================================================
# Expense Sheets
# =========================================================
class ExpenseSheetListView(BursorExpenditureMixin, E.ExpenseSheetListView):
    template_name = "bursor/expenditures/sheet_list.html"


class ExpenseSheetCreateView(
    BursorBaseSheetFormMixin,
    BursorSuccessUrlMixin,
    BursorExpenditureMixin,
    E.ExpenseSheetCreateView,
):
    template_name = "bursor/expenditures/sheet_edit.html"
    success_url_name = "bursor:bursor_sheet_list"
    stay_url_name = "bursor:bursor_sheet_update"


class ExpenseSheetUpdateView(
    BursorBaseSheetFormMixin,
    BursorSuccessUrlMixin,
    BursorExpenditureMixin,
    E.ExpenseSheetUpdateView,
):
    template_name = "bursor/expenditures/sheet_edit.html"
    success_url_name = "bursor:bursor_sheet_list"
    stay_url_name = "bursor:bursor_sheet_update"


class ExpenseSheetDetailView(BursorExpenditureMixin, E.ExpenseSheetDetailView):
    template_name = "bursor/expenditures/sheet_detail.html"


class ExpenseSheetPDFView(BursorExpenditureMixin, E.ExpenseSheetPDFView):
    pass


class ExpenseSheetSubmitView(BursorRequiredMixin, E.ExpenseSheetSubmitView):
    detail_url_name = "bursor:bursor_sheet_detail"


class ExpenseSheetApproveView(BursorRequiredMixin, E.ExpenseSheetApproveView):
    detail_url_name = "bursor:bursor_sheet_detail"


class ExpenseSheetRejectView(BursorRequiredMixin, E.ExpenseSheetRejectView):
    detail_url_name = "bursor:bursor_sheet_detail"


class ExpenseSheetMarkPurchasedView(BursorRequiredMixin, E.ExpenseSheetMarkPurchasedView):
    detail_url_name = "bursor:bursor_sheet_detail"


# =========================================================
# Daily Consumption
# =========================================================
class DailyConsumptionListView(BursorExpenditureMixin, E.DailyConsumptionListView):
    template_name = "bursor/expenditures/dailyconsumption_list.html"


class DailyConsumptionCreateView(BursorSuccessUrlMixin, BursorExpenditureMixin, E.DailyConsumptionCreateView):
    template_name = "bursor/expenditures/dailyconsumption_form.html"
    success_url_name = "bursor:bursor_dailyconsumption_list"


class DailyConsumptionUpdateView(BursorSuccessUrlMixin, BursorExpenditureMixin, E.DailyConsumptionUpdateView):
    template_name = "bursor/expenditures/dailyconsumption_form.html"
    success_url_name = "bursor:bursor_dailyconsumption_list"


class DailyConsumptionDeleteView(BursorSuccessUrlMixin, BursorExpenditureMixin, E.DailyConsumptionDeleteView):
    template_name = "bursor/expenditures/dailyconsumption_confirm_delete.html"
    success_url_name = "bursor:bursor_dailyconsumption_list"


# =========================================================
# Seasonal Products
# =========================================================
class SeasonalProductListView(BursorExpenditureMixin, E.SeasonalProductListView):
    template_name = "bursor/expenditures/seasonalproduct_list.html"


class SeasonalProductCreateView(BursorSuccessUrlMixin, BursorExpenditureMixin, E.SeasonalProductCreateView):
    template_name = "bursor/expenditures/seasonalproduct_form.html"
    success_url_name = "bursor:bursor_seasonalproduct_list"


class SeasonalProductUpdateView(BursorSuccessUrlMixin, BursorExpenditureMixin, E.SeasonalProductUpdateView):
    template_name = "bursor/expenditures/seasonalproduct_form.html"
    success_url_name = "bursor:bursor_seasonalproduct_list"


class SeasonalProductDeleteView(BursorSuccessUrlMixin, BursorExpenditureMixin, E.SeasonalProductDeleteView):
    template_name = "bursor/expenditures/seasonal/product_confirm_delete.html"
    success_url_name = "bursor:bursor_seasonalproduct_list"


class SeasonalProductPrintView(BursorExpenditureMixin, E.SeasonalProductPrintView):
    template_name = "bursor/expenditures/seasonal/product_list_print.html"


@bursor_required
def seasonalproduct_quick_create(request, *args, **kwargs):
    return E.SeasonalProductQuickCreateView.as_view()(request, *args, **kwargs)


# =========================================================
# Seasonal Purchases
# =========================================================
class SeasonalPurchaseListView(BursorExpenditureMixin, E.SeasonalPurchaseListView):
    template_name = "bursor/expenditures/seasonal/purchase_list.html"


class SeasonalPurchaseCreateView(BursorSuccessUrlMixin, BursorExpenditureMixin, E.SeasonalPurchaseCreateView):
    template_name = "bursor/expenditures/seasonalpurchase_form.html"
    success_url_name = "bursor:bursor_seasonalpurchase_list"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["product_quick_url"] = reverse("bursor:bursor_seasonalproduct_quick_create")
        return ctx


class SeasonalPurchaseUpdateView(BursorSuccessUrlMixin, BursorExpenditureMixin, E.SeasonalPurchaseUpdateView):
    template_name = "bursor/expenditures/seasonalpurchase_form.html"
    success_url_name = "bursor:bursor_seasonalpurchase_list"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["product_quick_url"] = reverse("bursor:bursor_seasonalproduct_quick_create")
        return ctx


class SeasonalPurchaseDeleteView(BursorSuccessUrlMixin, BursorExpenditureMixin, E.SeasonalPurchaseDeleteView):
    template_name = "bursor/expenditures/seasonal/purchase_confirm_delete.html"
    success_url_name = "bursor:bursor_seasonalpurchase_list"


class SeasonalPurchasePrintView(BursorExpenditureMixin, E.SeasonalPurchasePrintView):
    template_name = "bursor/expenditures/seasonal/purchase_print.html"


# =========================================================
# Processed Inventory / Products
# =========================================================
class ProcessedInventoryView(BursorExpenditureMixin, E.ProcessedInventoryView):
    template_name = "bursor/expenditures/processedproduct_list.html"


class ProcessedProductListView(BursorExpenditureMixin, E.ProcessedInventoryView):
    template_name = "bursor/expenditures/processedproduct_list.html"


class ProcessedProductCreateView(BursorSuccessUrlMixin, BursorExpenditureMixin, E.ProcessedProductCreateView):
    template_name = "bursor/expenditures/processedproduct_form.html"
    success_url_name = "bursor:bursor_processed_inventory"


class ProcessedProductUpdateView(BursorSuccessUrlMixin, BursorExpenditureMixin, E.ProcessedProductUpdateView):
    template_name = "bursor/expenditures/processedproduct_form.html"
    success_url_name = "bursor:bursor_processed_inventory"


class ProcessedProductDeleteView(BursorSuccessUrlMixin, BursorExpenditureMixin, E.ProcessedProductDeleteView):
    template_name = "bursor/expenditures/processedproduct_confirm_delete.html"
    success_url_name = "bursor:bursor_processed_inventory"


# =========================================================
# Processing Batches
# =========================================================
class ProcessingBatchListView(BursorExpenditureMixin, E.ProcessingBatchListView):
    template_name = "bursor/expenditures/processingbatch_list.html"


class ProcessingBatchCreateView(BursorSuccessUrlMixin, BursorExpenditureMixin, E.ProcessingBatchCreateView):
    template_name = "bursor/expenditures/processingbatch_form.html"
    success_url_name = "bursor:bursor_processed_inventory"


class ProcessingBatchUpdateView(BursorSuccessUrlMixin, BursorExpenditureMixin, E.ProcessingBatchUpdateView):
    template_name = "bursor/expenditures/processingbatch_form.html"
    success_url_name = "bursor:bursor_processingbatch_list"


class ProcessingBatchDeleteView(BursorSuccessUrlMixin, BursorExpenditureMixin, E.ProcessingBatchDeleteView):
    template_name = "bursor/expenditures/processingbatch_confirm_delete.html"
    success_url_name = "bursor:bursor_processingbatch_list"


# =========================================================
# Kitchen
# =========================================================
class KitchenPurchaseSheetListView(BursorExpenditureMixin, E.KitchenPurchaseSheetListView):
    template_name = "bursor/expenditures/kitchen/sheet_list.html"

    def get_context_data(self, **kw):
        ctx = super().get_context_data(**kw)
        q = self.request.GET.copy()
        q.pop("page", None)
        ctx["print_url"] = f'{reverse("bursor:bursor_kitchen_sheet_print")}?{q.urlencode()}'
        return ctx


class KitchenPurchaseSheetCreateView(
    BursorBaseSheetFormMixin,
    BursorSuccessUrlMixin,
    BursorExpenditureMixin,
    E.KitchenPurchaseSheetCreateView,
):
    template_name = "bursor/expenditures/kitchen/sheet_edit.html"
    success_url_name = "bursor:bursor_kitchen_sheet_list"
    stay_url_name = "bursor:bursor_kitchen_sheet_update"


class KitchenPurchaseSheetUpdateView(
    BursorBaseSheetFormMixin,
    BursorSuccessUrlMixin,
    BursorExpenditureMixin,
    E.KitchenPurchaseSheetUpdateView,
):
    template_name = "bursor/expenditures/kitchen/sheet_edit.html"
    success_url_name = "bursor:bursor_kitchen_sheet_list"
    stay_url_name = "bursor:bursor_kitchen_sheet_update"


class KitchenPurchaseSheetDetailView(BursorExpenditureMixin, E.KitchenPurchaseSheetDetailView):
    template_name = "bursor/expenditures/kitchen/sheet_detail.html"


class KitchenPurchaseSheetDeleteView(BursorSuccessUrlMixin, BursorExpenditureMixin, E.KitchenPurchaseSheetDeleteView):
    template_name = "bursor/expenditures/kitchen/sheet_confirm_delete.html"
    success_url_name = "bursor:bursor_kitchen_sheet_list"


class KitchenPurchaseSheetPDFView(BursorExpenditureMixin, E.KitchenPurchaseSheetPDFView):
    pass


class KitchenPurchaseSheetPrintView(BursorExpenditureMixin, E.KitchenPurchaseSheetPrintView):
    template_name = "bursor/expenditures/kitchen/sheet_list_print.html"


class KitchenSheetSubmitView(BursorRequiredMixin, E.KitchenSheetSubmitView):
    detail_url_name = "bursor:bursor_kitchen_sheet_detail"


class KitchenSheetApproveView(BursorRequiredMixin, E.KitchenSheetApproveView):
    detail_url_name = "bursor:bursor_kitchen_sheet_detail"


class KitchenSheetRejectView(BursorRequiredMixin, E.KitchenSheetRejectView):
    detail_url_name = "bursor:bursor_kitchen_sheet_detail"


class KitchenSheetMarkPurchasedView(BursorRequiredMixin, E.KitchenSheetMarkPurchasedView):
    detail_url_name = "bursor:bursor_kitchen_sheet_detail"


# =========================================================
# Notifications
# =========================================================
class NotificationListView(BursorExpenditureMixin, E.NotificationListView):
    template_name = "bursor/expenditures/notifications/list.html"


class MarkNotificationReadView(BursorRequiredMixin, E.MarkNotificationReadView):
    pass


class MarkAllNotificationsReadView(BursorRequiredMixin, E.MarkAllNotificationsReadView):
    pass


# =========================================================
# JSON endpoints
# =========================================================
@bursor_required
def raw_stock_json(request, *args, **kwargs):
    return E.RawStockJSON.as_view()(request, *args, **kwargs)


@bursor_required
def processed_stock_json(request, *args, **kwargs):
    return E.ProcessedStockJSON.as_view()(request, *args, **kwargs)


@bursor_required
def consumable_stock_json(request, *args, **kwargs):
    return E.ConsumableStockJSON.as_view()(request, *args, **kwargs)