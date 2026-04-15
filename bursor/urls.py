from __future__ import annotations

from django.urls import path

from .views import (
    BursorDashboardView,
    StudentListView,
    StudentDetailView,
    BursorSendSMSView,
    BursorSMSHistoryView,
    BursorSMSBalanceView,
    BursorSMSBulkDeleteView,
)
from . import finance_views as fv
from . import expenditures_views as ev

app_name = "bursor"

urlpatterns = [
    # =========================================================
    # Dashboard
    # =========================================================
    path("", BursorDashboardView.as_view(), name="bursor_dashboard"),
    path("home/", BursorDashboardView.as_view(), name="home"),
    path("dashboard/", BursorDashboardView.as_view(), name="dashboard"),

    # =========================================================
    # Students
    # =========================================================
    path("students/", StudentListView.as_view(), name="bursor_student_list"),
    path("students/<int:pk>/", StudentDetailView.as_view(), name="bursor_student_detail"),

    # =========================================================
    # SMS
    # =========================================================
    path("sms/send/", BursorSendSMSView.as_view(), name="bursor_sms_send"),
    path("sms/history/", BursorSMSHistoryView.as_view(), name="bursor_sms_history"),
    path("sms/balance/", BursorSMSBalanceView.as_view(), name="bursor_sms_balance"),
    path("sms/delete/", BursorSMSBulkDeleteView.as_view(), name="bursor_sms_bulk_delete"),

    # =========================================================
    # Finance / Budget
    # =========================================================
    path("finance/budgets/dashboard/", fv.BudgetDashboardView.as_view(), name="bursor_budget_dashboard"),
    path("finance/budgets/", fv.BudgetListView.as_view(), name="bursor_budget_list"),
    path("finance/budgets/new/", fv.BudgetCreateView.as_view(), name="bursor_budget_create"),
    path("finance/budgets/<int:pk>/edit/", fv.BudgetUpdateView.as_view(), name="bursor_budget_update"),
    path("finance/budgets/<int:pk>/delete/", fv.BudgetDeleteView.as_view(), name="bursor_budget_delete"),

    # =========================================================
    # Finance / School Fees
    # =========================================================
    path("finance/school-fees/", fv.SchoolFeesListView.as_view(), name="bursor_schoolfees_list"),
    path("finance/school-fees/new/", fv.SchoolFeesCreateView.as_view(), name="bursor_schoolfees_create"),
    path("finance/school-fees/<int:pk>/edit/", fv.SchoolFeesUpdateView.as_view(), name="bursor_schoolfees_update"),
    path("finance/school-fees/<int:pk>/delete/", fv.SchoolFeesDeleteView.as_view(), name="bursor_schoolfees_delete"),

    # =========================================================
    # Finance / Salary Invoices
    # =========================================================
    path("finance/salaries/", fv.SalaryInvoiceListView.as_view(), name="bursor_salaryinvoice_list"),
    path("finance/salaries/new/", fv.SalaryInvoiceCreateView.as_view(), name="bursor_salaryinvoice_create"),
    path("finance/salaries/<int:pk>/", fv.SalaryInvoiceDetailView.as_view(), name="bursor_salaryinvoice_detail"),
    path("finance/salaries/<int:pk>/edit/", fv.SalaryInvoiceUpdateView.as_view(), name="bursor_salaryinvoice_update"),
    path("finance/salaries/<int:pk>/delete/", fv.SalaryInvoiceDeleteView.as_view(), name="bursor_salaryinvoice_delete"),
    path("finance/salaries/staff/<int:pk>/defaults/", fv.staff_defaults, name="bursor_staff_defaults"),

    # =========================================================
    # Finance / Salary Approvals
    # =========================================================
    path("finance/salary-approvals/", fv.SalaryApprovalListView.as_view(), name="bursor_salaryapproval_list"),
    path("finance/salary-approvals/<int:pk>/", fv.SalaryApprovalDetailView.as_view(), name="bursor_salaryapproval_detail"),
    path("finance/salary-approvals/<int:pk>/action/", fv.SalaryApprovalActionView.as_view(), name="bursor_salaryapproval_action"),
    path("finance/salary-approvals/bulk/", fv.SalaryApprovalBulkActionView.as_view(), name="bursor_salaryapproval_bulk"),
    path("finance/salary-approvals/stats/", fv.salary_approval_stats, name="bursor_salaryapproval_stats"),

    # =========================================================
    # Finance / Invoices
    # =========================================================
    path("finance/invoices/", fv.InvoiceListView.as_view(), name="bursor_invoice_list"),
    path("finance/invoices/new/", fv.InvoiceCreateView.as_view(), name="bursor_invoice_create"),
    path("finance/invoices/<int:pk>/", fv.InvoiceDetailView.as_view(), name="bursor_invoice_detail"),
    path("finance/invoices/<int:pk>/edit/", fv.InvoiceUpdateView.as_view(), name="bursor_invoice_update"),
    path("finance/invoices/<int:pk>/delete/", fv.InvoiceDeleteView.as_view(), name="bursor_invoice_delete"),
    path("finance/invoices/<int:pk>/toggle/", fv.InvoiceToggleStatusView.as_view(), name="bursor_invoice_toggle"),
    path("finance/invoices/<int:pk>/delete-inline/", fv.InvoiceInlineDeleteView.as_view(), name="bursor_invoice_inline_delete"),
    path("finance/receipts/<int:pk>/delete-inline/", fv.ReceiptInlineDeleteView.as_view(), name="bursor_receipt_inline_delete"),
    path("finance/invoices/<int:pk>/apply-wallet/", fv.invoice_apply_wallet, name="bursor_invoice_apply_wallet"),

    # =========================================================
    # Finance / Receipts
    # =========================================================
    path("finance/receipts/new/", fv.ReceiptCreateView.as_view(), name="bursor_receipt_create"),
    path("finance/receipts/<int:pk>/edit/", fv.ReceiptUpdateView.as_view(), name="bursor_receipt_update"),
    path("finance/receipts/<int:pk>/delete/", fv.ReceiptDeleteView.as_view(), name="bursor_receipt_delete"),
    path("finance/receipts/reassign/<int:pk>/", fv.ReceiptReassignView.as_view(), name="bursor_receipt_reassign"),
    path("finance/receipts/unlink/<int:pk>/", fv.ReceiptUnlinkView.as_view(), name="bursor_receipt_unlink"),
    path("finance/receipts/student/<int:student_id>/new/", fv.StudentReceiptCreateView.as_view(), name="bursor_student_receipt_create"),

    # =========================================================
    # Finance / Advance receipts / wallet
    # =========================================================
    path("finance/advances/", fv.AdvanceReceiptListView.as_view(), name="bursor_advance_receipt_list"),
    path("finance/advances/new/", fv.AdvanceReceiptCreateView.as_view(), name="bursor_advance_receipt_create"),
    path("finance/wallet/<int:pk>/", fv.WalletHistoryView.as_view(), name="bursor_wallet_history"),

    # =========================================================
    # Finance / API helpers
    # =========================================================
    path("finance/api/eligible-students/", fv.eligible_students, name="bursor_api_eligible_students"),
    path("finance/api/school-fees-options/", fv.school_fees_options, name="bursor_api_school_fees_options"),
    path("finance/api/last-school-fees/", fv.last_school_fees, name="bursor_api_last_school_fees"),
    path("finance/api/student-search/", fv.student_search, name="bursor_api_student_search"),
    path("finance/api/get-school-fees/", fv.get_school_fees, name="bursor_api_get_school_fees"),
    path("finance/api/get-student-class/", fv.get_student_class, name="bursor_api_get_student_class"),
    path("finance/api/get-student-balance/", fv.get_student_balance, name="bursor_api_get_student_balance"),
    path("finance/api/get-remaining-balance/", fv.get_remaining_balance, name="bursor_api_get_remaining_balance"),
    path("finance/api/uniform-price/", fv.get_uniform_price, name="bursor_api_uniform_price"),
    path("finance/api/student/<int:student_id>/info/", fv.student_info_api, name="bursor_api_student_info"),

    # =========================================================
    # Finance / Print / PDF
    # =========================================================
    path("finance/print/salary/", fv.print_pdf, name="bursor_print_salary"),
    path("finance/print/salary/save/", fv.save_pdf, name="bursor_print_salary_save"),
    path("finance/print/salary-slip/<int:pk>/", fv.salary_slip_view, name="bursor_salary_slip_view"),
    path("finance/print/salary-slip/<int:pk>/pdf/", fv.generate_salary_slip, name="bursor_salary_slip_pdf"),
    path("finance/print/invoice/<int:pk>/", fv.invoice_view, name="bursor_print_invoice_view"),
    path("finance/print/invoice/<int:pk>/pdf/", fv.generate_invoice, name="bursor_print_invoice_pdf"),
    path("finance/print/receipt/<int:receipt_id>/", fv.receipt_view, name="bursor_print_receipt_view"),
    path("finance/print/receipt/<int:pk>/pdf/", fv.generate_receipt, name="bursor_print_receipt_pdf"),

    # =========================================================
    # Finance / Uniforms
    # =========================================================
    path("finance/uniforms/", fv.uniform_list, name="bursor_uniform_list"),
    path("finance/uniforms/entries/new/", fv.uniform_create, name="bursor_uniform_create"),
    path("finance/uniforms/student/<int:student_id>/", fv.uniform_detail, name="bursor_uniform_detail"),
    path("finance/uniforms/<int:pk>/edit/", fv.uniform_update, name="bursor_uniform_update"),
    path("finance/uniforms/<int:pk>/delete/", fv.uniform_delete, name="bursor_uniform_delete"),
    path("finance/uniforms/payments/", fv.student_uniform_list, name="bursor_student_uniform_list"),
    path("finance/uniforms/payments/student/<int:student_id>/new/", fv.student_uniform_create, name="bursor_student_uniform_create"),
    path("finance/uniforms/payments/<int:pk>/edit/", fv.student_uniform_update, name="bursor_student_uniform_update"),
    path("finance/uniforms/payments/<int:pk>/delete/", fv.student_uniform_delete, name="bursor_student_uniform_delete"),

    # =========================================================
    # Finance / Uniform Types
    # =========================================================
    path("finance/uniform-types/", fv.UniformTypeListView.as_view(), name="bursor_uniformtype_list"),
    path("finance/uniform-types/new/", fv.UniformTypeCreateView.as_view(), name="bursor_uniformtype_create"),
    path("finance/uniform-types/<int:pk>/edit/", fv.UniformTypeUpdateView.as_view(), name="bursor_uniformtype_update"),
    path("finance/uniform-types/<int:pk>/delete/", fv.UniformTypeDeleteView.as_view(), name="bursor_uniformtype_delete"),

    # =========================================================
    # Expenditures / Dashboard + Stock
    # =========================================================
    path("expenditures/dashboard/", ev.ExpenditureDashboardView.as_view(), name="bursor_expenditure_dashboard"),
    path("expenditures/stock/", ev.StockDashboardView.as_view(), name="bursor_stock_dashboard"),
    path("expenditures/kitchen/dashboard/", ev.KitchenDashboardView.as_view(), name="bursor_kitchen_dashboard"),

    # =========================================================
    # Expenditures / AJAX stock helpers
    # =========================================================
    path("expenditures/ajax/raw-stock/", ev.raw_stock_json, name="bursor_ajax_raw_stock"),
    path("expenditures/ajax/processed-stock/", ev.processed_stock_json, name="bursor_ajax_processed_stock"),
    path("expenditures/inventory/consumable/stock/", ev.consumable_stock_json, name="bursor_consumable_stock_json"),

    # =========================================================
    # Expenditures / Budget lines
    # =========================================================
    path("expenditures/budgetlines/", ev.BudgetLineListView.as_view(), name="bursor_budgetline_list"),
    path("expenditures/budgetlines/add/", ev.BudgetLineCreateView.as_view(), name="bursor_budgetline_create"),
    path("expenditures/budgetlines/<int:pk>/edit/", ev.BudgetLineUpdateView.as_view(), name="bursor_budgetline_update"),
    path("expenditures/budgetlines/<int:pk>/delete/", ev.BudgetLineDeleteView.as_view(), name="bursor_budgetline_delete"),
    path("expenditures/budget-lines/quick-create/", ev.budgetline_quick_create, name="bursor_budgetline_quick_create"),

    # =========================================================
    # Expenditures / Expense sheets
    # =========================================================
    path("expenditures/sheets/", ev.ExpenseSheetListView.as_view(), name="bursor_sheet_list"),
    path("expenditures/sheets/add/", ev.ExpenseSheetCreateView.as_view(), name="bursor_sheet_create"),
    path("expenditures/sheets/<int:pk>/", ev.ExpenseSheetDetailView.as_view(), name="bursor_sheet_detail"),
    path("expenditures/sheets/<int:pk>/edit/", ev.ExpenseSheetUpdateView.as_view(), name="bursor_sheet_update"),
    path("expenditures/sheets/<int:pk>/submit/", ev.ExpenseSheetSubmitView.as_view(), name="bursor_sheet_submit"),
    path("expenditures/sheets/<int:pk>/approve/", ev.ExpenseSheetApproveView.as_view(), name="bursor_sheet_approve"),
    path("expenditures/sheets/<int:pk>/reject/", ev.ExpenseSheetRejectView.as_view(), name="bursor_sheet_reject"),
    path("expenditures/sheets/<int:pk>/purchased/", ev.ExpenseSheetMarkPurchasedView.as_view(), name="bursor_sheet_mark_purchased"),
    path("expenditures/sheets/<int:pk>/pdf/", ev.ExpenseSheetPDFView.as_view(), name="bursor_sheet_pdf"),

    # =========================================================
    # Expenditures / Daily consumption
    # =========================================================
    path("expenditures/inventory/consumption/", ev.DailyConsumptionListView.as_view(), name="bursor_dailyconsumption_list"),
    path("expenditures/inventory/consumption/add/", ev.DailyConsumptionCreateView.as_view(), name="bursor_dailyconsumption_create"),
    path("expenditures/inventory/consumption/<int:pk>/edit/", ev.DailyConsumptionUpdateView.as_view(), name="bursor_dailyconsumption_update"),
    path("expenditures/inventory/consumption/<int:pk>/delete/", ev.DailyConsumptionDeleteView.as_view(), name="bursor_dailyconsumption_delete"),

    # =========================================================
    # Expenditures / Seasonal products
    # =========================================================
    path("expenditures/inventory/products/", ev.SeasonalProductListView.as_view(), name="bursor_seasonalproduct_list"),
    path("expenditures/inventory/products/add/", ev.SeasonalProductCreateView.as_view(), name="bursor_seasonalproduct_create"),
    path("expenditures/inventory/products/<int:pk>/edit/", ev.SeasonalProductUpdateView.as_view(), name="bursor_seasonalproduct_update"),
    path("expenditures/inventory/products/<int:pk>/delete/", ev.SeasonalProductDeleteView.as_view(), name="bursor_seasonalproduct_delete"),
    path("expenditures/inventory/products/print/", ev.SeasonalProductPrintView.as_view(), name="bursor_seasonalproduct_print"),
    path("expenditures/inventory/products/quick-create/", ev.seasonalproduct_quick_create, name="bursor_seasonalproduct_quick_create"),

    # =========================================================
    # Expenditures / Seasonal purchases
    # =========================================================
    path("expenditures/inventory/purchases/", ev.SeasonalPurchaseListView.as_view(), name="bursor_seasonalpurchase_list"),
    path("expenditures/inventory/purchases/add/", ev.SeasonalPurchaseCreateView.as_view(), name="bursor_seasonalpurchase_create"),
    path("expenditures/inventory/purchases/<int:pk>/edit/", ev.SeasonalPurchaseUpdateView.as_view(), name="bursor_seasonalpurchase_update"),
    path("expenditures/inventory/purchases/<int:pk>/delete/", ev.SeasonalPurchaseDeleteView.as_view(), name="bursor_seasonalpurchase_delete"),
    path("expenditures/inventory/purchases/print/", ev.SeasonalPurchasePrintView.as_view(), name="bursor_seasonalpurchase_print"),

    # =========================================================
    # Expenditures / Processed inventory + products
    # =========================================================
    path("expenditures/inventory/processed/", ev.ProcessedInventoryView.as_view(), name="bursor_processed_inventory"),
    path("expenditures/inventory/processed/list/", ev.ProcessedProductListView.as_view(), name="bursor_processedproduct_list"),
    path("expenditures/inventory/processed/add/", ev.ProcessedProductCreateView.as_view(), name="bursor_processedproduct_create"),
    path("expenditures/inventory/processed/<int:pk>/edit/", ev.ProcessedProductUpdateView.as_view(), name="bursor_processedproduct_update"),
    path("expenditures/inventory/processed/<int:pk>/delete/", ev.ProcessedProductDeleteView.as_view(), name="bursor_processedproduct_delete"),

    # =========================================================
    # Expenditures / Processing batches
    # =========================================================
    path("expenditures/inventory/processing/", ev.ProcessingBatchListView.as_view(), name="bursor_processingbatch_list"),
    path("expenditures/inventory/processing/add/", ev.ProcessingBatchCreateView.as_view(), name="bursor_processingbatch_create"),
    path("expenditures/inventory/processing/new/<int:product_id>/", ev.ProcessingBatchCreateView.as_view(), name="bursor_processingbatch_add_for_product"),
    path("expenditures/inventory/processing/<int:pk>/edit/", ev.ProcessingBatchUpdateView.as_view(), name="bursor_processingbatch_update"),
    path("expenditures/inventory/processing/<int:pk>/delete/", ev.ProcessingBatchDeleteView.as_view(), name="bursor_processingbatch_delete"),

    # =========================================================
    # Expenditures / Kitchen sheets
    # =========================================================
    path("expenditures/kitchen/purchases/", ev.KitchenPurchaseSheetListView.as_view(), name="bursor_kitchen_sheet_list"),
    path("expenditures/kitchen/purchases/add/", ev.KitchenPurchaseSheetCreateView.as_view(), name="bursor_kitchen_sheet_create"),
    path("expenditures/kitchen/purchases/<int:pk>/", ev.KitchenPurchaseSheetDetailView.as_view(), name="bursor_kitchen_sheet_detail"),
    path("expenditures/kitchen/purchases/<int:pk>/edit/", ev.KitchenPurchaseSheetUpdateView.as_view(), name="bursor_kitchen_sheet_update"),
    path("expenditures/kitchen/purchases/<int:pk>/delete/", ev.KitchenPurchaseSheetDeleteView.as_view(), name="bursor_kitchen_sheet_delete"),
    path("expenditures/kitchen/purchases/<int:pk>/pdf/", ev.KitchenPurchaseSheetPDFView.as_view(), name="bursor_kitchen_sheet_pdf"),
    path("expenditures/kitchen/purchases/print/", ev.KitchenPurchaseSheetPrintView.as_view(), name="bursor_kitchen_sheet_print"),
    path("expenditures/kitchen/purchases/<int:pk>/submit/", ev.KitchenSheetSubmitView.as_view(), name="bursor_kitchen_sheet_submit"),
    path("expenditures/kitchen/purchases/<int:pk>/approve/", ev.KitchenSheetApproveView.as_view(), name="bursor_kitchen_sheet_approve"),
    path("expenditures/kitchen/purchases/<int:pk>/reject/", ev.KitchenSheetRejectView.as_view(), name="bursor_kitchen_sheet_reject"),
    path("expenditures/kitchen/purchases/<int:pk>/purchased/", ev.KitchenSheetMarkPurchasedView.as_view(), name="bursor_kitchen_sheet_mark_purchased"),

    # =========================================================
    # Expenditures / Notifications
    # =========================================================
    path("expenditures/notifications/", ev.NotificationListView.as_view(), name="bursor_notifications_list"),
    path("expenditures/notifications/<int:pk>/read/", ev.MarkNotificationReadView.as_view(), name="bursor_notification_mark_read"),
    path("expenditures/notifications/read-all/", ev.MarkAllNotificationsReadView.as_view(), name="bursor_notifications_mark_all_read"),
]