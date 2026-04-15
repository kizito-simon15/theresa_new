from django.urls import path

from . import views
from .reports_views import (
    FeesCollectionReportView,
    InvoiceReportView,
    ReportsHomeView,
    SalaryReportView,
)



urlpatterns = [
    # =========================================================
    # Landing / dashboard
    # =========================================================
    path("", views.SelectLinkView.as_view(), name="select_link"),

    # =========================================================
    # Invoices (fees)
    # =========================================================
    path("invoices/", views.InvoiceListView.as_view(), name="invoice-list"),
    path("invoices/create/", views.InvoiceCreateView.as_view(), name="invoice-create"),
    path("invoices/<int:pk>/detail/", views.InvoiceDetailView.as_view(), name="invoice-detail"),
    path("invoices/<int:pk>/update/", views.InvoiceUpdateView.as_view(), name="invoice-update"),
    path("invoices/<int:pk>/delete/", views.InvoiceDeleteView.as_view(), name="invoice-delete"),
    path("invoices/<int:pk>/toggle/", views.InvoiceToggleStatusView.as_view(), name="invoice-toggle"),
    path("invoices/<int:pk>/inline-delete/", views.InvoiceInlineDeleteView.as_view(), name="invoice-inline-delete"),

    # Invoice print / PDF
    path("invoices/<int:pk>/view/", views.invoice_view, name="invoice-print"),
    path("invoices/<int:pk>/generate/", views.generate_invoice, name="invoice-generate"),

    # Wallet apply to invoice
    path("invoices/<int:pk>/apply-wallet/", views.invoice_apply_wallet, name="invoice-apply-wallet"),

    # =========================================================
    # Receipts
    # =========================================================
    path("receipts/create/", views.ReceiptCreateView.as_view(), name="receipt-create"),
    path("receipts/create/student/<int:student_id>/", views.StudentReceiptCreateView.as_view(), name="student-receipt-create"),
    path("receipts/<int:pk>/update/", views.ReceiptUpdateView.as_view(), name="receipt-update"),
    path("receipts/<int:pk>/delete/", views.ReceiptDeleteView.as_view(), name="receipt-delete"),
    path("receipts/<int:pk>/inline-delete/", views.ReceiptInlineDeleteView.as_view(), name="receipt-inline-delete"),

    # Receipt print / PDF
    path("receipts/<int:receipt_id>/view/", views.receipt_view, name="receipt-view"),
    path("receipts/<int:pk>/generate/", views.generate_receipt, name="generate-receipt"),

    # Receipt maintenance
    path("receipts/<int:pk>/reassign/", views.ReceiptReassignView.as_view(), name="receipt-reassign"),
    path("receipts/<int:pk>/unlink/", views.ReceiptUnlinkView.as_view(), name="receipt-unlink"),

    # =========================================================
    # Advance receipts / wallet top-ups
    # =========================================================
    path("advance-receipts/", views.AdvanceReceiptListView.as_view(), name="advance-receipt-list"),
    path("advance-receipts/create/", views.AdvanceReceiptCreateView.as_view(), name="advance-receipt-create"),

    # Wallet history
    path("students/<int:pk>/wallet-history/", views.WalletHistoryView.as_view(), name="wallet-history"),

    # =========================================================
    # Budgets
    # =========================================================
    path("budgets/dashboard/", views.BudgetDashboardView.as_view(), name="budget-dashboard"),
    path("budgets/", views.BudgetListView.as_view(), name="budget-list"),
    path("budgets/create/", views.BudgetCreateView.as_view(), name="budget-create"),
    path("budgets/<int:pk>/edit/", views.BudgetUpdateView.as_view(), name="budget-update"),
    path("budgets/<int:pk>/delete/", views.BudgetDeleteView.as_view(), name="budget-delete"),

    # =========================================================
    # School fees CRUD
    # =========================================================
    path("school-fees/", views.SchoolFeesListView.as_view(), name="school-fees-list"),
    path("school-fees/create/", views.SchoolFeesCreateView.as_view(), name="school-fees-create"),
    path("school-fees/<int:pk>/update/", views.SchoolFeesUpdateView.as_view(), name="school-fees-update"),
    path("school-fees/<int:pk>/delete/", views.SchoolFeesDeleteView.as_view(), name="school-fees-delete"),

    # =========================================================
    # Salaries / payslips
    # =========================================================
    path("salaries/", views.SalaryInvoiceListView.as_view(), name="salary-invoice-list"),
    path("salaries/create/", views.SalaryInvoiceCreateView.as_view(), name="salary-invoice-create"),
    path("salaries/<int:pk>/detail/", views.SalaryInvoiceDetailView.as_view(), name="salary-invoice-detail"),
    path("salaries/<int:pk>/update/", views.SalaryInvoiceUpdateView.as_view(), name="salary-invoice-update"),
    path("salaries/<int:pk>/delete/", views.SalaryInvoiceDeleteView.as_view(), name="salary-invoice-delete"),
    path("salaries/print/", views.print_pdf, name="print_pdf"),
    path("salaries/save/", views.save_pdf, name="save-pdf"),

    # Salary approvals
    path("approvals/", views.SalaryApprovalListView.as_view(), name="salary-approval-list"),
    path("approvals/<int:pk>/", views.SalaryApprovalDetailView.as_view(), name="salary-approval-detail"),
    path("approvals/<int:pk>/action/", views.SalaryApprovalActionView.as_view(), name="salary-approval-action"),
    path("approvals/bulk/", views.SalaryApprovalBulkActionView.as_view(), name="salary-approval-bulk"),
    path("approvals/stats/", views.salary_approval_stats, name="salary-approval-stats"),
    
    #salary slip 
    path("salaries/<int:pk>/slip/", views.salary_slip_view, name="salary-slip-view"),
    path("salaries/<int:pk>/slip/download/", views.generate_salary_slip, name="salary-slip-download"),

    # =========================================================
    # Uniforms / student uniforms
    # =========================================================
    path("uniforms/", views.uniform_list, name="uniform_list"),
    path("uniforms/create/", views.uniform_create, name="uniform-create"),
    path("uniforms/<int:student_id>/detail/", views.uniform_detail, name="uniform-detail"),
    path("uniforms/<int:pk>/update/", views.uniform_update, name="uniform-update"),
    path("uniforms/<int:pk>/delete/", views.uniform_delete, name="uniform-delete"),

    path("student-uniforms/", views.student_uniform_list, name="student-uniform-list"),
    path("student-uniforms/<int:student_id>/create/", views.student_uniform_create, name="student-uniform-create"),
    path("student-uniforms/<int:pk>/update/", views.student_uniform_update, name="student-uniform-update"),
    path("student-uniforms/<int:pk>/delete/", views.student_uniform_delete, name="student-uniform-delete"),

    path("uniform-types/", views.UniformTypeListView.as_view(), name="uniformtype_list"),
    path("uniform-types/create/", views.UniformTypeCreateView.as_view(), name="uniformtype-create"),
    path("uniform-types/<int:pk>/update/", views.UniformTypeUpdateView.as_view(), name="uniformtype-update"),
    path("uniform-types/<int:pk>/delete/", views.UniformTypeDeleteView.as_view(), name="uniformtype-delete"),

    # =========================================================
    # AJAX / JSON helpers for invoice form and related flows
    # =========================================================
    path("ajax/eligible-students/", views.eligible_students, name="eligible-students"),
    path("ajax/school-fees-options/", views.school_fees_options, name="school-fees-options"),
    path("ajax/last-school-fees/", views.last_school_fees, name="last-school-fees"),

    path("students/search/", views.student_search, name="student-search"),
    path("students/class/", views.get_student_class, name="get-student-class"),
    path("students/balance/", views.get_student_balance, name="get-student-balance"),
    path("students/<int:student_id>/info/", views.student_info_api, name="student-info-api"),

    path("school-fees/get/", views.get_school_fees, name="get-school-fees"),
    path("remaining-balance/", views.get_remaining_balance, name="get-remaining-balance"),
    path("uniform-price/", views.get_uniform_price, name="get-uniform-price"),
    path("api/staff/<int:pk>/defaults/", views.staff_defaults, name="staff-defaults"),

    # =========================================================
    # Reports
    # =========================================================
    path("reports/", ReportsHomeView.as_view(), name="finance-reports"),
    path("reports/fees/", FeesCollectionReportView.as_view(), name="report-fees-collection"),
    path("reports/invoices/", InvoiceReportView.as_view(), name="report-invoices"),
    path("reports/salaries/", SalaryReportView.as_view(), name="report-salaries"),
]