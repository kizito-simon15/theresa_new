# dashboard/views.py
from __future__ import annotations

import calendar, json
from decimal import Decimal
from typing  import Any, Dict, Final, List

from django.db.models import (
    Sum, F, Count, DecimalField, Value, Q
)
from django.db.models.functions import ExtractMonth, Coalesce
from django.utils                import timezone
from django.views.generic        import TemplateView

# ─── core / finance / inventory models ──────────────────────────────────────
from apps.students.models  import Student
from apps.staffs.models    import Staff
from apps.corecode.models  import AcademicSession, Installment
from apps.finance.models   import Invoice, Receipt, SalaryInvoice
from expenditures.models   import (
    Expenditure,                   # proxy for ExpenseLine (persisted total_cost)
    SheetStatus,                   # approvals for ExpenseSheet
    SeasonalProduct, ProcessedProduct,
    SeasonalPurchase, ProcessingBatch,
)

# ─── constants & helpers ───────────────────────────────────────────────────
DECIMAL : Final = DecimalField(max_digits=16, decimal_places=2)
DEC_ZERO: Final = Value(Decimal("0"), output_field=DECIMAL)
MONTHS  : Final = [calendar.month_abbr[i] for i in range(1, 13)]
YEAR    : Final = timezone.localdate().year

INV_ONE = Value(1, output_field=DECIMAL)  # count invoices via Decimal to keep types uniform

def _series_sum_model(model, date_field: str, expr) -> List[float]:
    """
    Monthly sum for the current YEAR. Forces Decimal throughout to avoid
    Integer/Decimal mixed-type FieldError.
    """
    base = [0.0] * 12
    rows = (
        model.objects
             .filter(**{f"{date_field}__year": YEAR})
             .annotate(m=ExtractMonth(date_field))
             .values("m")
             .annotate(v=Coalesce(Sum(expr, output_field=DECIMAL), DEC_ZERO, output_field=DECIMAL))
    )
    for r in rows:
        base[r["m"] - 1] = float(r["v"] or 0)
    return base

def _series_sum_qs(qs, date_field: str, expr) -> List[float]:
    base = [0.0] * 12
    rows = (
        qs.filter(**{f"{date_field}__year": YEAR})
          .annotate(m=ExtractMonth(date_field))
          .values("m")
          .annotate(v=Coalesce(Sum(expr, output_field=DECIMAL), DEC_ZERO, output_field=DECIMAL))
    )
    for r in rows:
        base[r["m"] - 1] = float(r["v"] or 0)
    return base

def _student_pie() -> tuple[list[str], list[int]]:
    qs = (
        Student.objects
               .filter(current_status="active", completed=False)
               .values("current_class__name")
               .annotate(c=Count("id"))
               .order_by()
    )
    return (
        [d["current_class__name"] or "N/A" for d in qs],
        [d["c"] for d in qs],
    )


class DashboardView(TemplateView):
    template_name = "home.html"

    def get_context_data(self, **kw) -> Dict[str, Any]:
        ctx   = super().get_context_data(**kw)
        today = timezone.localdate()

        # ── KPI tiles ---------------------------------------------------
        students = Student.objects.count()
        staff    = Staff.objects.count()

        sess  = AcademicSession.objects.filter(current=True).first()
        inst  = Installment.objects.filter(current=True).first()
        inv_qs = Invoice.objects.all()
        if sess and inst:
            inv_qs = inv_qs.filter(session=sess, installment=inst)

        inv_cnt   = inv_qs.count()
        inv_total = inv_qs.aggregate(
            t=Coalesce(Sum("invoice_amount", output_field=DECIMAL), DEC_ZERO, output_field=DECIMAL)
        )["t"] or Decimal(0)
        inv_paid  = Receipt.objects.filter(invoice__in=inv_qs).aggregate(
            t=Coalesce(Sum("amount_paid", output_field=DECIMAL), DEC_ZERO, output_field=DECIMAL)
        )["t"] or Decimal(0)
        inv_bal   = inv_total - inv_paid

        payroll_qs    = SalaryInvoice.objects.filter(month__year=today.year, month__month=today.month)
        payroll_slips = payroll_qs.count()
        payroll_total = payroll_qs.aggregate(
            t=Coalesce(Sum("net_salary", output_field=DECIMAL), DEC_ZERO, output_field=DECIMAL)
        )["t"] or Decimal(0)

        # Expenses (APPROVED expense lines, seasonal buys, processing fees) + payroll
        spent_exp = Expenditure.objects.filter(sheet__status=SheetStatus.APPROVED).aggregate(
            t=Coalesce(Sum("total_cost", output_field=DECIMAL), DEC_ZERO, output_field=DECIMAL)
        )["t"] or Decimal(0)
        spent_season  = SeasonalPurchase.objects.aggregate(
            t=Coalesce(Sum("total_cost", output_field=DECIMAL), DEC_ZERO, output_field=DECIMAL)
        )["t"] or Decimal(0)
        spent_procfee = ProcessingBatch.objects.aggregate(
            t=Coalesce(Sum("processing_fee", output_field=DECIMAL), DEC_ZERO, output_field=DECIMAL)
        )["t"] or Decimal(0)
        spent_total   = spent_exp + spent_season + spent_procfee + payroll_total

        income_total  = Receipt.objects.aggregate(
            t=Coalesce(Sum("amount_paid", output_field=DECIMAL), DEC_ZERO, output_field=DECIMAL)
        )["t"] or Decimal(0)
        net_balance   = income_total - spent_total

        stock_raw  = sum(p.stock_raw     or 0 for p in SeasonalProduct.objects.all())
        stock_proc = sum(p.stock_on_hand or 0 for p in ProcessedProduct.objects.all())

        ctx["kpi_cards"] = [
            ("Students",      students,             "",                        "🎓"),
            ("Staff",         staff,                "",                        "👔"),
            ("Invoices",      inv_cnt,              f"{inv_total:,.0f}",       "💳"),
            ("Fees Paid",     f"{inv_paid:,.0f}",   f"Bal {inv_bal:,.0f}",     "💰"),
            ("Payroll",       payroll_slips,        f"{payroll_total:,.0f}",   "🧾"),
            ("Expenditure",   f"{spent_total:,.0f}",f"Net {net_balance:,.0f}", "💸"),
            ("Raw Stock",     f"{stock_raw:,.0f}",  "kg",                      "🌾"),
            ("Processed",     f"{stock_proc:,.0f}", "kg/lt",                   "🏭"),
        ]

        # ── Monthly series ----------------------------------------------
        income_m  = _series_sum_model(Receipt,          "date_paid",  F("amount_paid"))

        exp_qs    = Expenditure.objects.filter(sheet__status=SheetStatus.APPROVED)
        exp_m     = _series_sum_qs   (exp_qs,           "date",       F("total_cost"))

        sbuy_m    = _series_sum_model(SeasonalPurchase, "date",       F("total_cost"))
        fee_m     = _series_sum_model(ProcessingBatch,  "date",       F("processing_fee"))
        payroll_m = _series_sum_model(SalaryInvoice,    "month",      F("net_salary"))

        invcnt_m  = _series_sum_model(Invoice,          "created_at", INV_ONE)

        cash_out_m = [sum(x) for x in zip(exp_m, sbuy_m, fee_m, payroll_m)]
        net_m      = [inc - out for inc, out in zip(income_m, cash_out_m)]

        # ── Pie: students per class ------------------------------------
        pie_labels, pie_vals = _student_pie()

        # ── inject to template -----------------------------------------
        ctx.update(
            THIS_YEAR               = YEAR,
            bar_labels_income       = json.dumps(MONTHS),
            bar_vals_income         = json.dumps(income_m),
            bar_vals_seasonal_buy   = json.dumps(sbuy_m),
            bar_vals_processing_fee = json.dumps(fee_m),
            bar_vals_payroll        = json.dumps(payroll_m),
            bar_vals_invoices       = json.dumps(invcnt_m),

            line_vals_expense  = json.dumps(exp_m),
            line_vals_cash_out = json.dumps(cash_out_m),
            line_vals_net      = json.dumps(net_m),

            pie_labels  = json.dumps(pie_labels),
            pie_values  = json.dumps(pie_vals),

            total_income  = f"{sum(income_m):,.0f}",
            total_expense = f"{sum(cash_out_m):,.0f}",
            net_balance   = f"{net_balance:,.0f}",
        )
        return ctx
