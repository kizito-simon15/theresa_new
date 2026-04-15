# apps/finance/reports_views.py
from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict

from django.contrib.auth.mixins import LoginRequiredMixin, PermissionRequiredMixin
from django.db.models import Prefetch, Sum
from django.http import HttpRequest, HttpResponse, JsonResponse, StreamingHttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.generic import TemplateView, View

from apps.corecode.models import AcademicSession, StudentClass
from .models import AdvanceReceipt, Invoice, Receipt, SalaryInvoice, SchoolFees


DEC2 = Decimal("0.01")


def _r2(v: Any) -> Decimal:
    try:
        return Decimal(v or 0).quantize(DEC2, ROUND_HALF_UP)
    except Exception:
        return Decimal("0.00")


def _wants_json(request: HttpRequest) -> bool:
    fmt = (request.GET.get("format") or "").lower().strip()
    if fmt == "json":
        return True
    accept = request.headers.get("Accept", "")
    return "application/json" in accept or accept.strip() == "*/*"


def _end_of_month(d: date) -> date:
    nxt = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
    return nxt - timedelta(days=1)


def _shift_month(d: date, months: int) -> date:
    y = d.year + (d.month - 1 + months) // 12
    m = (d.month - 1 + months) % 12 + 1
    day = min(d.day, _end_of_month(date(y, m, 1)).day)
    return date(y, m, day)


@dataclass
class PeriodRange:
    start: date
    end: date
    label: str
    period: str  # month|6m|year|custom


def _parse_ym(s: str) -> date | None:
    try:
        dt = datetime.strptime(s, "%Y-%m")
        return date(dt.year, dt.month, 1)
    except Exception:
        return None


def _parse_ymd(s: str) -> date | None:
    try:
        dt = datetime.strptime(s, "%Y-%m-%d")
        return dt.date()
    except Exception:
        return None


def get_period_range(request: HttpRequest) -> PeriodRange:
    """
    GET params supported:
      - period: month | 6m | year | custom
      - month: YYYY-MM (for month/6m)
      - year: YYYY (for year)
      - from: YYYY-MM-DD and to: YYYY-MM-DD (for custom)
    Defaults:
      period=month, month=current month.
    """
    today = timezone.localdate()
    period = (request.GET.get("period") or "month").lower().strip()

    if period == "custom":
        d1 = _parse_ymd(request.GET.get("from") or "")
        d2 = _parse_ymd(request.GET.get("to") or "")
        if not d1 or not d2:
            start = today.replace(day=1)
            end = _end_of_month(start)
            return PeriodRange(start=start, end=end, label=start.strftime("%b %Y"), period="month")
        if d2 < d1:
            d1, d2 = d2, d1
        return PeriodRange(start=d1, end=d2, label=f"{d1} → {d2}", period="custom")

    if period == "year":
        y_raw = (request.GET.get("year") or "").strip()
        y = int(y_raw) if y_raw.isdigit() else today.year
        start = date(y, 1, 1)
        end = date(y, 12, 31)
        return PeriodRange(start=start, end=end, label=str(y), period="year")

    # month or 6m
    m_raw = (request.GET.get("month") or today.strftime("%Y-%m")).strip()
    m_start = _parse_ym(m_raw) or today.replace(day=1)

    if period == "6m":
        end = _end_of_month(m_start)
        start = _shift_month(m_start, -5).replace(day=1)
        return PeriodRange(
            start=start,
            end=end,
            label=f"{start.strftime('%b %Y')} → {end.strftime('%b %Y')}",
            period="6m",
        )

    start = m_start.replace(day=1)
    end = _end_of_month(start)
    return PeriodRange(start=start, end=end, label=start.strftime("%b %Y"), period="month")


def _invoice_expected(inv: Invoice) -> Decimal:
    """
    Expected amount helper (supports different invoice implementations).
    """
    try:
        return Decimal(inv.expected_amount() or 0)
    except Exception:
        return Decimal(getattr(inv, "amount_payable", 0) or 0)


# ============================================================================
# REPORT HOME
# ============================================================================
class ReportsHomeView(LoginRequiredMixin, PermissionRequiredMixin, TemplateView):
    template_name = "finance/reports/home.html"
    permission_required = "finance.view_invoice"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        pr = get_period_range(self.request)

        # Receipts KPIs (cash vs credit applied)
        receipts = Receipt.objects.filter(date_paid__range=[pr.start, pr.end]).only("amount_paid", "payment_method")

        cash_total = Decimal(0)
        credit_total = Decimal(0)
        for r in receipts:
            amt = Decimal(r.amount_paid or 0)
            if (r.payment_method or "").upper() == "CREDIT":
                credit_total += amt
            else:
                cash_total += amt

        # Wallet topups (AdvanceReceipt)
        adv_total = (
            AdvanceReceipt.objects.filter(date_received__range=[pr.start, pr.end])
            .aggregate(t=Sum("amount_received"))
            .get("t")
            or Decimal(0)
        )

        # Salary net (robust filter)
        sal_qs = SalaryInvoice.objects.all()
        if hasattr(SalaryInvoice, "issued_date"):
            sal_qs = sal_qs.filter(issued_date__range=[pr.start, pr.end])
        elif hasattr(SalaryInvoice, "month"):
            sal_qs = sal_qs.filter(month__range=[pr.start, pr.end])

        net_total = (
            sal_qs.aggregate(t=Sum("net_salary")).get("t") or Decimal(0)
        )

        ctx.update(
            pr=pr,
            cash_receipts=_r2(cash_total),
            wallet_applied=_r2(credit_total),
            wallet_topups=_r2(adv_total),
            salary_net=_r2(net_total),
            # used for your period picker defaults
            months_hint=timezone.localdate().strftime("%Y-%m"),
            sessions=AcademicSession.objects.all().order_by("-id"),
        )
        return ctx


# ============================================================================
# FEES COLLECTION REPORT (Receipts + Wallet)
# ============================================================================
class FeesCollectionReportView(LoginRequiredMixin, PermissionRequiredMixin, View):
    permission_required = "finance.view_receipt"
    template_name = "finance/reports/fees_collection.html"

    def get(self, request: HttpRequest):
        pr = get_period_range(request)

        receipts_qs = (
            Receipt.objects.filter(date_paid__range=[pr.start, pr.end])
            .select_related("invoice", "invoice__class_for", "invoice__school_fees")
            .only(
                "amount_paid",
                "payment_method",
                "date_paid",
                "invoice_id",
                "invoice__class_for_id",
                "invoice__class_for__name",
                "invoice__school_fees__category",
            )
        )

        cash_total = Decimal(0)
        credit_total = Decimal(0)

        by_class: Dict[str, Dict[str, Decimal]] = {}
        by_category: Dict[str, Dict[str, Decimal]] = {}

        for r in receipts_qs:
            amt = Decimal(r.amount_paid or 0)
            method = (r.payment_method or "").upper()
            cls = getattr(getattr(r.invoice, "class_for", None), "name", "") or "No Class"
            cat = getattr(getattr(r.invoice, "school_fees", None), "category", "") or "Uncategorized"

            if method == "CREDIT":
                credit_total += amt
            else:
                cash_total += amt

            bc = by_class.setdefault(cls, {"cash": Decimal(0), "credit": Decimal(0), "total": Decimal(0)})
            if method == "CREDIT":
                bc["credit"] += amt
            else:
                bc["cash"] += amt
            bc["total"] += amt

            bg = by_category.setdefault(cat, {"cash": Decimal(0), "credit": Decimal(0), "total": Decimal(0)})
            if method == "CREDIT":
                bg["credit"] += amt
            else:
                bg["cash"] += amt
            bg["total"] += amt

        adv_qs = AdvanceReceipt.objects.filter(date_received__range=[pr.start, pr.end]).only("amount_received", "payment_method")
        topups_total = Decimal(0)
        topups_by_method: Dict[str, Decimal] = {}
        for a in adv_qs:
            amt = Decimal(a.amount_received or 0)
            topups_total += amt
            m = (getattr(a, "payment_method", "") or "UNKNOWN").upper()
            topups_by_method[m] = topups_by_method.get(m, Decimal(0)) + amt

        rows_class = [
            {"name": k, "cash": _r2(v["cash"]), "credit": _r2(v["credit"]), "total": _r2(v["total"])}
            for k, v in sorted(by_class.items(), key=lambda x: x[0])
        ]
        rows_cat = [
            {"name": k, "cash": _r2(v["cash"]), "credit": _r2(v["credit"]), "total": _r2(v["total"])}
            for k, v in sorted(by_category.items(), key=lambda x: x[0])
        ]

        if request.GET.get("export") == "csv":
            return self._export_csv(pr, rows_class, rows_cat, _r2(cash_total), _r2(credit_total), _r2(topups_total))

        if _wants_json(request):
            return JsonResponse(
                {
                    "period": {"start": str(pr.start), "end": str(pr.end), "label": pr.label, "period": pr.period},
                    "totals": {
                        "cash_receipts": str(_r2(cash_total)),
                        "wallet_applied": str(_r2(credit_total)),
                        "wallet_topups": str(_r2(topups_total)),
                    },
                    "by_class": rows_class,
                    "by_category": rows_cat,
                    "wallet_topups_by_method": {k: str(_r2(v)) for k, v in topups_by_method.items()},
                }
            )

        return render(
            request,
            self.template_name,
            {
                "pr": pr,
                "cash_total": _r2(cash_total),
                "credit_total": _r2(credit_total),
                "topups_total": _r2(topups_total),
                "rows_class": rows_class,
                "rows_cat": rows_cat,
                "topups_by_method": {k: _r2(v) for k, v in topups_by_method.items()},
            },
        )

    def _export_csv(self, pr: PeriodRange, rows_class, rows_cat, cash_total, credit_total, topups_total):
        buff = io.StringIO()
        writer = csv.writer(buff)

        def stream():
            writer.writerow(["FEES COLLECTION REPORT", pr.label, str(pr.start), str(pr.end)])
            yield buff.getvalue(); buff.seek(0); buff.truncate(0)

            writer.writerow(["Totals"])
            writer.writerow(["Cash receipts (non-credit)", str(cash_total)])
            writer.writerow(["Wallet applied (CREDIT receipts)", str(credit_total)])
            writer.writerow(["Wallet topups (AdvanceReceipt)", str(topups_total)])
            yield buff.getvalue(); buff.seek(0); buff.truncate(0)

            writer.writerow([])
            writer.writerow(["By Class"])
            writer.writerow(["Class", "Cash", "Credit", "Total"])
            for r in rows_class:
                writer.writerow([r["name"], str(r["cash"]), str(r["credit"]), str(r["total"])])
                yield buff.getvalue(); buff.seek(0); buff.truncate(0)

            writer.writerow([])
            writer.writerow(["By Category"])
            writer.writerow(["Category", "Cash", "Credit", "Total"])
            for r in rows_cat:
                writer.writerow([r["name"], str(r["cash"]), str(r["credit"]), str(r["total"])])
                yield buff.getvalue(); buff.seek(0); buff.truncate(0)

        resp = StreamingHttpResponse(stream(), content_type="text/csv")
        resp["Content-Disposition"] = 'attachment; filename="fees_collection_report.csv"'
        return resp


# ============================================================================
# INVOICE REPORT (Expected vs Paid vs Balance) AS-OF PERIOD END
# ============================================================================
class InvoiceReportView(LoginRequiredMixin, PermissionRequiredMixin, View):
    permission_required = "finance.view_invoice"
    template_name = "finance/reports/invoices.html"

    def get(self, request: HttpRequest):
        pr = get_period_range(request)

        session_id = (request.GET.get("session") or "").strip()
        class_id = (request.GET.get("class") or "").strip()
        category = (request.GET.get("category") or "").strip()

        inv_qs = (
            Invoice.objects
            .select_related("student", "session", "installment", "class_for", "school_fees")
            .prefetch_related(
                Prefetch(
                    "receipts",
                    queryset=Receipt.objects.filter(date_paid__lte=pr.end).order_by("date_paid", "id"),
                )
            )
            .order_by("student__surname", "student__firstname", "id")
        )

        if session_id:
            inv_qs = inv_qs.filter(session_id=session_id)
        if class_id:
            inv_qs = inv_qs.filter(class_for_id=class_id)
        if category:
            inv_qs = inv_qs.filter(school_fees__category__iexact=category)

        total_expected = Decimal(0)
        total_cash = Decimal(0)
        total_credit = Decimal(0)
        total_due_only = Decimal(0)
        total_overpaid = Decimal(0)

        by_class: Dict[str, Dict[str, Decimal]] = {}
        by_category: Dict[str, Dict[str, Decimal]] = {}

        for inv in inv_qs:
            expected = _invoice_expected(inv)

            cash = Decimal(0)
            credit = Decimal(0)
            for r in inv.receipts.all():
                amt = Decimal(r.amount_paid or 0)
                if (r.payment_method or "").upper() == "CREDIT":
                    credit += amt
                else:
                    cash += amt

            paid = cash + credit
            bal = expected - paid  # can be negative
            due = bal if bal > 0 else Decimal(0)
            over = (-bal) if bal < 0 else Decimal(0)

            total_expected += expected
            total_cash += cash
            total_credit += credit
            total_due_only += due
            total_overpaid += over

            cls = getattr(inv.class_for, "name", "") or "No Class"
            cat = getattr(inv.school_fees, "category", "") or "Uncategorized"

            bc = by_class.setdefault(cls, {"expected": Decimal(0), "cash": Decimal(0), "credit": Decimal(0), "due": Decimal(0), "over": Decimal(0)})
            bc["expected"] += expected
            bc["cash"] += cash
            bc["credit"] += credit
            bc["due"] += due
            bc["over"] += over

            bg = by_category.setdefault(cat, {"expected": Decimal(0), "cash": Decimal(0), "credit": Decimal(0), "due": Decimal(0), "over": Decimal(0)})
            bg["expected"] += expected
            bg["cash"] += cash
            bg["credit"] += credit
            bg["due"] += due
            bg["over"] += over

        rows_class = [
            {"name": k, "expected": _r2(v["expected"]), "cash": _r2(v["cash"]), "credit": _r2(v["credit"]), "due": _r2(v["due"]), "overpaid": _r2(v["over"])}
            for k, v in sorted(by_class.items(), key=lambda x: x[0])
        ]
        rows_cat = [
            {"name": k, "expected": _r2(v["expected"]), "cash": _r2(v["cash"]), "credit": _r2(v["credit"]), "due": _r2(v["due"]), "overpaid": _r2(v["over"])}
            for k, v in sorted(by_category.items(), key=lambda x: x[0])
        ]

        if request.GET.get("export") == "csv":
            return self._export_csv(
                pr,
                rows_class,
                rows_cat,
                _r2(total_expected),
                _r2(total_cash),
                _r2(total_credit),
                _r2(total_due_only),
                _r2(total_overpaid),
            )

        if _wants_json(request):
            return JsonResponse(
                {
                    "period": {"start": str(pr.start), "end": str(pr.end), "label": pr.label, "period": pr.period},
                    "filters": {"session": session_id, "class": class_id, "category": category},
                    "totals": {
                        "expected": str(_r2(total_expected)),
                        "cash": str(_r2(total_cash)),
                        "credit_applied": str(_r2(total_credit)),
                        "due_only": str(_r2(total_due_only)),
                        "overpaid": str(_r2(total_overpaid)),
                    },
                    "by_class": rows_class,
                    "by_category": rows_cat,
                }
            )

        fee_categories = (
            SchoolFees.objects.values_list("category", flat=True).distinct().order_by("category")
            if hasattr(SchoolFees, "category")
            else []
        )

        return render(
            request,
            self.template_name,
            {
                "pr": pr,
                "sessions": AcademicSession.objects.all().order_by("-id"),
                "classes": StudentClass.objects.all().order_by("name"),
                "fee_categories": fee_categories,
                "filters": {"session": session_id, "class": class_id, "category": category},
                "total_expected": _r2(total_expected),
                "total_cash": _r2(total_cash),
                "total_credit": _r2(total_credit),
                "total_due": _r2(total_due_only),
                "total_overpaid": _r2(total_overpaid),
                "rows_class": rows_class,
                "rows_cat": rows_cat,
            },
        )

    def _export_csv(self, pr: PeriodRange, rows_class, rows_cat, exp, cash, credit, due, over):
        buff = io.StringIO()
        writer = csv.writer(buff)

        def stream():
            writer.writerow(["INVOICE REPORT (AS-OF PERIOD END)", pr.label, str(pr.start), str(pr.end)])
            yield buff.getvalue(); buff.seek(0); buff.truncate(0)

            writer.writerow(["Totals"])
            writer.writerow(["Expected", str(exp)])
            writer.writerow(["Paid (cash)", str(cash)])
            writer.writerow(["Credit applied", str(credit)])
            writer.writerow(["Balance due (positive only)", str(due)])
            writer.writerow(["Overpaid", str(over)])
            yield buff.getvalue(); buff.seek(0); buff.truncate(0)

            writer.writerow([])
            writer.writerow(["By Class"])
            writer.writerow(["Class", "Expected", "Cash", "Credit", "Due", "Overpaid"])
            for r in rows_class:
                writer.writerow([r["name"], str(r["expected"]), str(r["cash"]), str(r["credit"]), str(r["due"]), str(r["overpaid"])])
                yield buff.getvalue(); buff.seek(0); buff.truncate(0)

            writer.writerow([])
            writer.writerow(["By Category"])
            writer.writerow(["Category", "Expected", "Cash", "Credit", "Due", "Overpaid"])
            for r in rows_cat:
                writer.writerow([r["name"], str(r["expected"]), str(r["cash"]), str(r["credit"]), str(r["due"]), str(r["overpaid"])])
                yield buff.getvalue(); buff.seek(0); buff.truncate(0)

        resp = StreamingHttpResponse(stream(), content_type="text/csv")
        resp["Content-Disposition"] = 'attachment; filename="invoice_report.csv"'
        return resp


# ============================================================================
# SALARY REPORT (SalaryInvoice totals)
# ============================================================================
class SalaryReportView(LoginRequiredMixin, PermissionRequiredMixin, View):
    permission_required = "finance.view_salaryinvoice"
    template_name = "finance/reports/salaries.html"

    def get(self, request: HttpRequest):
        pr = get_period_range(request)

        qs = SalaryInvoice.objects.select_related("staff", "budget").prefetch_related("deductions")

        if hasattr(SalaryInvoice, "issued_date"):
            qs = qs.filter(issued_date__range=[pr.start, pr.end])
        elif hasattr(SalaryInvoice, "month"):
            qs = qs.filter(month__range=[pr.start, pr.end])

        dept = (request.GET.get("department") or "").strip()
        if dept:
            qs = qs.filter(staff__department__icontains=dept)

        gross = Decimal(0)
        net = Decimal(0)
        paye = Decimal(0)
        nssf = Decimal(0)
        wcf = Decimal(0)
        helsb = Decimal(0)
        other_ded = Decimal(0)

        by_dept: Dict[str, Dict[str, Decimal]] = {}

        for s in qs:
            gross += Decimal(getattr(s, "gross_salary", 0) or 0)
            net += Decimal(getattr(s, "net_salary", 0) or 0)
            paye += Decimal(getattr(s, "paye_amount", 0) or 0)
            nssf += Decimal(getattr(s, "nssf_amount", 0) or 0)
            wcf += Decimal(getattr(s, "wcf_amount", 0) or 0)
            helsb += Decimal(getattr(s, "helsb_amount", 0) or 0)

            try:
                for d in s.deductions.all():
                    other_ded += Decimal(getattr(d, "amount", 0) or 0)
            except Exception:
                pass

            dep_name = (getattr(getattr(s, "staff", None), "department", "") or "Unknown").strip() or "Unknown"
            b = by_dept.setdefault(dep_name, {"gross": Decimal(0), "net": Decimal(0)})
            b["gross"] += Decimal(getattr(s, "gross_salary", 0) or 0)
            b["net"] += Decimal(getattr(s, "net_salary", 0) or 0)

        rows_dept = [{"name": k, "gross": _r2(v["gross"]), "net": _r2(v["net"])} for k, v in sorted(by_dept.items(), key=lambda x: x[0])]

        if request.GET.get("export") == "csv":
            return self._export_csv(pr, rows_dept, _r2(gross), _r2(net), _r2(paye), _r2(nssf), _r2(wcf), _r2(helsb), _r2(other_ded))

        if _wants_json(request):
            return JsonResponse(
                {
                    "period": {"start": str(pr.start), "end": str(pr.end), "label": pr.label, "period": pr.period},
                    "filters": {"department": dept},
                    "totals": {
                        "gross": str(_r2(gross)),
                        "net": str(_r2(net)),
                        "paye": str(_r2(paye)),
                        "nssf": str(_r2(nssf)),
                        "wcf": str(_r2(wcf)),
                        "helsb": str(_r2(helsb)),
                        "other_deductions": str(_r2(other_ded)),
                    },
                    "by_department": rows_dept,
                    "count": qs.count(),
                }
            )

        return render(
            request,
            self.template_name,
            {
                "pr": pr,
                "filters": {"department": dept},
                "count": qs.count(),
                "gross": _r2(gross),
                "net": _r2(net),
                "paye": _r2(paye),
                "nssf": _r2(nssf),
                "wcf": _r2(wcf),
                "helsb": _r2(helsb),
                "other_deductions": _r2(other_ded),
                "rows_dept": rows_dept,
            },
        )

    def _export_csv(self, pr: PeriodRange, rows_dept, gross, net, paye, nssf, wcf, helsb, other):
        buff = io.StringIO()
        writer = csv.writer(buff)

        def stream():
            writer.writerow(["SALARY REPORT", pr.label, str(pr.start), str(pr.end)])
            yield buff.getvalue(); buff.seek(0); buff.truncate(0)

            writer.writerow(["Totals"])
            writer.writerow(["Gross", str(gross)])
            writer.writerow(["Net", str(net)])
            writer.writerow(["PAYE", str(paye)])
            writer.writerow(["NSSF", str(nssf)])
            writer.writerow(["WCF", str(wcf)])
            writer.writerow(["HELSB", str(helsb)])
            writer.writerow(["Other deductions", str(other)])
            yield buff.getvalue(); buff.seek(0); buff.truncate(0)

            writer.writerow([])
            writer.writerow(["By Department"])
            writer.writerow(["Department", "Gross", "Net"])
            for r in rows_dept:
                writer.writerow([r["name"], str(r["gross"]), str(r["net"])])
                yield buff.getvalue(); buff.seek(0); buff.truncate(0)

        resp = StreamingHttpResponse(stream(), content_type="text/csv")
        resp["Content-Disposition"] = 'attachment; filename="salary_report.csv"'
        return resp