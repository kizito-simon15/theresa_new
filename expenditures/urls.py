# apps/expenditures/urls.py
from django.urls import path
from django.views.generic import RedirectView

from .reports_views import (
    ExpenditureReportsDashboardView,
    ExpenditureReportsExportPDFView,
)

from .views import (
    # Dashboards & AJAX
    ExpenditureDashboardView,
    StockDashboardView,
    KitchenDashboardView,
    RawStockJSON,
    ProcessedStockJSON,
    ConsumableStockJSON,

    # Budget lines
    BudgetLineListView,
    BudgetLineCreateView,
    BudgetLineUpdateView,
    BudgetLineDeleteView,
    BudgetLineQuickCreateView,

    # Expense sheets
    ExpenseSheetListView,
    ExpenseSheetCreateView,
    ExpenseSheetUpdateView,
    ExpenseSheetDetailView,
    ExpenseSheetSubmitView,
    ExpenseSheetApproveView,
    ExpenseSheetRejectView,
    ExpenseSheetMarkPurchasedView,
    ExpenseSheetPDFView,

    # Seasonal products
    SeasonalProductListView,
    SeasonalProductCreateView,
    SeasonalProductUpdateView,
    SeasonalProductDeleteView,
    SeasonalProductPrintView,
    SeasonalProductQuickCreateView,

    # Seasonal purchases
    SeasonalPurchaseListView,
    SeasonalPurchaseCreateView,
    SeasonalPurchaseUpdateView,
    SeasonalPurchaseDeleteView,
    SeasonalPurchasePrintView,

    # Processed inventory + CRUD
    ProcessedInventoryView,
    ProcessedProductCreateView,
    ProcessedProductUpdateView,
    ProcessedProductDeleteView,

    # Processing batches
    ProcessingBatchCreateView,
    ProcessingBatchUpdateView,
    ProcessingBatchDeleteView,

    # Daily consumption
    DailyConsumptionListView,
    DailyConsumptionCreateView,
    DailyConsumptionUpdateView,
    DailyConsumptionDeleteView,

    # Kitchen sheets
    KitchenPurchaseSheetListView,
    KitchenPurchaseSheetCreateView,
    KitchenPurchaseSheetUpdateView,
    KitchenPurchaseSheetDetailView,
    KitchenPurchaseSheetDeleteView,
    KitchenPurchaseSheetPDFView,
    KitchenPurchaseSheetPrintView,

    # Kitchen approvals
    KitchenSheetSubmitView,
    KitchenSheetApproveView,
    KitchenSheetRejectView,
    KitchenSheetMarkPurchasedView,

    # Notifications
    NotificationListView,
    MarkNotificationReadView,
    MarkAllNotificationsReadView,
)

# ✅ Forms (robust import for expense sheet header form)
from .forms import (
    BudgetLineForm,
    SeasonalProductForm,
    SeasonalPurchaseForm,
    ProcessedProductForm,
    ProcessingBatchForm,
    DailyConsumptionForm,
    KitchenPurchaseSheetForm,
)

try:
    # baadhi ya systems ziliitwa hivi
    from .forms import ExpenseSheetHeaderForm
except ImportError:
    # fallback kwa jina jipya/lililopo kwenye views.py
    from .forms import ExpenseSheetForm as ExpenseSheetHeaderForm


urlpatterns = [
    # ═════════ Dashboards ════════════════════════════════════════
    path("dashboard/", ExpenditureDashboardView.as_view(), name="expenditure_dashboard"),
    path("inventory/stock/", StockDashboardView.as_view(), name="stock_dashboard"),
    path("kitchen/dashboard/", KitchenDashboardView.as_view(), name="kitchen_dashboard"),

    # ═════════ AJAX helpers ══════════════════════════════════════
    path("ajax/raw-stock/", RawStockJSON.as_view(), name="ajax_raw_stock"),
    path("ajax/processed-stock/", ProcessedStockJSON.as_view(), name="ajax_processed_stock"),
    path("inventory/consumable/stock/", ConsumableStockJSON.as_view(), name="consumable_stock_json"),

    # ═════════ Budget lines ══════════════════════════════════════
    path("budgetlines/", BudgetLineListView.as_view(), name="budgetline_list"),
    path("budget-lines/quick-create/", BudgetLineQuickCreateView.as_view(), name="budgetline_quick_create"),
    path("budgetlines/add/", BudgetLineCreateView.as_view(form_class=BudgetLineForm), name="budgetline_create"),
    path("budgetlines/<int:pk>/edit/", BudgetLineUpdateView.as_view(form_class=BudgetLineForm), name="budgetline_update"),
    path("budgetlines/<int:pk>/delete/", BudgetLineDeleteView.as_view(), name="budgetline_delete"),

    # ═════════ Expense Sheets ════════════════════════════════════
    path("sheets/", ExpenseSheetListView.as_view(), name="sheet_list"),
    path("sheets/add/", ExpenseSheetCreateView.as_view(form_class=ExpenseSheetHeaderForm), name="sheet_create"),
    path("sheets/<int:pk>/edit/", ExpenseSheetUpdateView.as_view(form_class=ExpenseSheetHeaderForm), name="sheet_update"),
    path("sheets/<int:pk>/", ExpenseSheetDetailView.as_view(), name="sheet_detail"),

    # state transitions
    path("sheets/<int:pk>/submit/", ExpenseSheetSubmitView.as_view(), name="sheet_submit"),
    path("sheets/<int:pk>/approve/", ExpenseSheetApproveView.as_view(), name="sheet_approve"),
    path("sheets/<int:pk>/reject/", ExpenseSheetRejectView.as_view(), name="sheet_reject"),
    path("sheets/<int:pk>/purchased/", ExpenseSheetMarkPurchasedView.as_view(), name="sheet_mark_purchased"),
    path("sheets/<int:pk>/pdf/", ExpenseSheetPDFView.as_view(), name="sheet_pdf"),

    # ═════════ Seasonal products (RAW master list) ═══════════════
    path("inventory/products/", SeasonalProductListView.as_view(), name="seasonalproduct_list"),
    path("inventory/products/add/", SeasonalProductCreateView.as_view(form_class=SeasonalProductForm), name="seasonalproduct_create"),
    path("inventory/products/<int:pk>/edit/", SeasonalProductUpdateView.as_view(form_class=SeasonalProductForm), name="seasonalproduct_update"),
    path("inventory/products/<int:pk>/delete/", SeasonalProductDeleteView.as_view(), name="seasonalproduct_delete"),
    path("inventory/products/print/", SeasonalProductPrintView.as_view(), name="seasonalproduct_print"),
    path("inventory/products/quick-create/", SeasonalProductQuickCreateView.as_view(), name="seasonalproduct_quick_create"),

    # ═════════ Seasonal purchases (RAW buys) ═════════════════════
    path("inventory/purchases/", SeasonalPurchaseListView.as_view(), name="seasonalpurchase_list"),
    path("inventory/purchases/add/", SeasonalPurchaseCreateView.as_view(form_class=SeasonalPurchaseForm), name="seasonalpurchase_create"),
    path("inventory/purchases/<int:pk>/edit/", SeasonalPurchaseUpdateView.as_view(form_class=SeasonalPurchaseForm), name="seasonalpurchase_update"),
    path("inventory/purchases/<int:pk>/delete/", SeasonalPurchaseDeleteView.as_view(), name="seasonalpurchase_delete"),
    path("inventory/purchases/print/", SeasonalPurchasePrintView.as_view(), name="seasonalpurchase_print"),

    # ═════════ Combined processed inventory (single screen) ══════
    path("inventory/processed/", ProcessedInventoryView.as_view(), name="processed_inventory"),

    # backward-compat redirects (optional)
    path("inventory/processing/", RedirectView.as_view(pattern_name="processed_inventory", permanent=False), name="processingbatch_list"),
    path("inventory/processed/list/", RedirectView.as_view(pattern_name="processed_inventory", permanent=False), name="processedproduct_list"),

    # ═════════ Processed products CRUD ═══════════════════════════
    path("inventory/processed/add/", ProcessedProductCreateView.as_view(form_class=ProcessedProductForm), name="processedproduct_create"),
    path("inventory/processed/<int:pk>/edit/", ProcessedProductUpdateView.as_view(form_class=ProcessedProductForm), name="processedproduct_update"),
    path("inventory/processed/<int:pk>/delete/", ProcessedProductDeleteView.as_view(), name="processedproduct_delete"),

    # ═════════ Processing batches CRUD ═══════════════════════════
    path("inventory/processing/add/", ProcessingBatchCreateView.as_view(form_class=ProcessingBatchForm), name="processingbatch_create"),
    path("inventory/processing/new/<int:product_id>/", ProcessingBatchCreateView.as_view(form_class=ProcessingBatchForm), name="processingbatch_add_for_product"),
    path("inventory/processing/<int:pk>/edit/", ProcessingBatchUpdateView.as_view(form_class=ProcessingBatchForm), name="processingbatch_update"),
    path("inventory/processing/<int:pk>/delete/", ProcessingBatchDeleteView.as_view(), name="processingbatch_delete"),

    # ═════════ Daily consumption ═════════════════════════════════
    path("inventory/consumption/", DailyConsumptionListView.as_view(), name="dailyconsumption_list"),
    path("inventory/consumption/add/", DailyConsumptionCreateView.as_view(form_class=DailyConsumptionForm), name="dailyconsumption_create"),
    path("inventory/consumption/<int:pk>/edit/", DailyConsumptionUpdateView.as_view(form_class=DailyConsumptionForm), name="dailyconsumption_update"),
    path("inventory/consumption/<int:pk>/delete/", DailyConsumptionDeleteView.as_view(), name="dailyconsumption_delete"),

    # ═════════ Kitchen purchase sheets ═══════════════════════════
    path("kitchen/purchases/", KitchenPurchaseSheetListView.as_view(), name="kitchen_sheet_list"),
    path("kitchen/purchases/add/", KitchenPurchaseSheetCreateView.as_view(form_class=KitchenPurchaseSheetForm), name="kitchen_sheet_create"),
    path("kitchen/purchases/<int:pk>/", KitchenPurchaseSheetDetailView.as_view(), name="kitchen_sheet_detail"),
    path("kitchen/purchases/<int:pk>/edit/", KitchenPurchaseSheetUpdateView.as_view(form_class=KitchenPurchaseSheetForm), name="kitchen_sheet_update"),
    path("kitchen/purchases/<int:pk>/delete/", KitchenPurchaseSheetDeleteView.as_view(), name="kitchen_sheet_delete"),
    path("kitchen/purchases/<int:pk>/pdf/", KitchenPurchaseSheetPDFView.as_view(), name="kitchen_sheet_pdf"),
    path("kitchen/purchases/print/", KitchenPurchaseSheetPrintView.as_view(), name="kitchen_sheet_print"),

    # ✅ Kitchen approvals (Draft → Submit → Approve/Reject → Mark Purchased)
    path("kitchen/purchases/<int:pk>/submit/", KitchenSheetSubmitView.as_view(), name="kitchen_sheet_submit"),
    path("kitchen/purchases/<int:pk>/approve/", KitchenSheetApproveView.as_view(), name="kitchen_sheet_approve"),
    path("kitchen/purchases/<int:pk>/reject/", KitchenSheetRejectView.as_view(), name="kitchen_sheet_reject"),
    path("kitchen/purchases/<int:pk>/purchased/", KitchenSheetMarkPurchasedView.as_view(), name="kitchen_sheet_mark_purchased"),

    # ═════════ Notifications ════════════════════════════════════
    path("notifications/", NotificationListView.as_view(), name="notifications_list"),
    path("notifications/<int:pk>/read/", MarkNotificationReadView.as_view(), name="notification_mark_read"),
    path("notifications/read-all/", MarkAllNotificationsReadView.as_view(), name="notifications_mark_all_read"),

    # ═════════ Reports ═══════════════════════════════════════════
    path("reports/", ExpenditureReportsDashboardView.as_view(), name="exp_reports"),
    path("reports/export/pdf/", ExpenditureReportsExportPDFView.as_view(), name="exp_reports_export_pdf"),
]