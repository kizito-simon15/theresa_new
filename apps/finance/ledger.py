# -*- coding: utf-8 -*-
"""
apps/finance/ledger.py – updated (Apr 2026)

Purpose
-------
Operational ledger / dashboard helpers for finance reporting.

Core accounting view
--------------------
- Recognized income:
    Receipt rows attached to invoices (invoice_id != None)
- Advance / wallet inflows:
    Receipt rows not attached to invoices (invoice_id == None)
- Payroll outflow:
    SalaryInvoice.net_salary
- Operational outflows:
    pulled from expenditures app if available
- Journal / opening balances:
    optional best-effort support if such models exist

Design notes
------------
- This module is intentionally tolerant of missing optional models.
- It is safe to use even when TreasuryAccount / RevenueStream / Journal models
  are not yet present in the current project.
"""

from __future__ import annotations

import csv
import io
import logging
from dataclasses import dataclass, asdict
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from django.apps import apps
from django.db.models import Q, QuerySet, Sum, Value, DecimalField
from django.db.models.functions import Coalesce
from django.http import HttpResponse, JsonResponse

from .models import Budget, Receipt, SalaryInvoice

logger = logging.getLogger(__name__)

DEC2 = Decimal("0.01")
DECIMAL = DecimalField(max_digits=16, decimal_places=2)
DEC_ZERO = Value(Decimal("0.00"), output_field=DECIMAL)


def _r2(v: Any) -> Decimal:
    try:
        return Decimal(v or 0).quantize(DEC2, ROUND_HALF_UP)
    except Exception:
        return Decimal("0.00")


def _sum(qs: QuerySet, field: str) -> Decimal:
    try:
        val = qs.aggregate(t=Coalesce(Sum(field, output_field=DECIMAL), DEC_ZERO))["t"]
        return _r2(val)
    except Exception:
        return Decimal("0.00")


def _model_or_none(app_label: str, model_name: str):
    try:
        return apps.get_model(app_label, model_name)
    except Exception:
        return None


# Optional finance/accounting models
TreasuryAccount = _model_or_none("finance", "TreasuryAccount")
RevenueStream = _model_or_none("finance", "RevenueStream")
JournalEntry = _model_or_none("finance", "JournalEntry")
JournalLine = _model_or_none("finance", "JournalLine")
OpeningBalanceBatch = _model_or_none("finance", "OpeningBalanceBatch")
OpeningBalanceLine = _model_or_none("finance", "OpeningBalanceLine")


@dataclass
class LedgerSnapshot:
    opening_balance: Decimal = Decimal("0.00")
    recognized_income: Decimal = Decimal("0.00")
    advance_inflows: Decimal = Decimal("0.00")
    total_cash_in: Decimal = Decimal("0.00")
    payroll_outflows: Decimal = Decimal("0.00")
    operations_outflows: Decimal = Decimal("0.00")
    journal_outflows: Decimal = Decimal("0.00")
    total_cash_out: Decimal = Decimal("0.00")
    closing_balance: Decimal = Decimal("0.00")

    @property
    def net_movement(self) -> Decimal:
        return _r2(self.total_cash_in - self.total_cash_out)

    def as_dict(self) -> dict[str, str]:
        payload = asdict(self)
        payload["net_movement"] = self.net_movement
        return {
            key: str(_r2(value)) if isinstance(value, Decimal) else str(value)
            for key, value in payload.items()
        }


class LedgerService:
    """
    Ledger/reporting service.

    Filters supported:
    - date_from / date_to
    - treasury_account_id (optional if model/field exists)
    - revenue_stream_id (optional if model/field exists)
    - academic_session_id
    """

    def __init__(
        self,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        treasury_account_id: int | None = None,
        revenue_stream_id: int | None = None,
        academic_session_id: int | None = None,
    ):
        self.date_from = date_from
        self.date_to = date_to
        self.treasury_account_id = treasury_account_id
        self.revenue_stream_id = revenue_stream_id
        self.academic_session_id = academic_session_id

    # ───────────────────────── query filters ─────────────────────────

    def _date_q(self, field_name: str) -> Q:
        q = Q()
        if self.date_from:
            q &= Q(**{f"{field_name}__gte": self.date_from})
        if self.date_to:
            q &= Q(**{f"{field_name}__lte": self.date_to})
        return q

    def _date_before_q(self, field_name: str) -> Q:
        q = Q()
        if self.date_from:
            q &= Q(**{f"{field_name}__lt": self.date_from})
        return q

    def _receipt_qs(self) -> QuerySet:
        qs = Receipt.objects.all()

        q = self._date_q("date_paid")
        if q:
            qs = qs.filter(q)

        if self.treasury_account_id:
            try:
                qs = qs.filter(treasury_account_id=self.treasury_account_id)
            except Exception:
                pass

        if self.revenue_stream_id:
            try:
                qs = qs.filter(revenue_stream_id=self.revenue_stream_id)
            except Exception:
                pass

        if self.academic_session_id:
            qs = qs.filter(
                Q(invoice__session_id=self.academic_session_id)
                | Q(invoice__isnull=True)
            )

        return qs

    def _receipt_before_qs(self) -> QuerySet:
        qs = Receipt.objects.all()

        q = self._date_before_q("date_paid")
        if q:
            qs = qs.filter(q)
        else:
            qs = qs.none()

        if self.treasury_account_id:
            try:
                qs = qs.filter(treasury_account_id=self.treasury_account_id)
            except Exception:
                pass

        if self.revenue_stream_id:
            try:
                qs = qs.filter(revenue_stream_id=self.revenue_stream_id)
            except Exception:
                pass

        if self.academic_session_id:
            qs = qs.filter(
                Q(invoice__session_id=self.academic_session_id)
                | Q(invoice__isnull=True)
            )

        return qs

    def _salary_qs(self) -> QuerySet:
        qs = SalaryInvoice.objects.all()

        if self.date_from:
            qs = qs.filter(issued_date__gte=self.date_from)
        if self.date_to:
            qs = qs.filter(issued_date__lte=self.date_to)

        if self.academic_session_id:
            try:
                qs = qs.filter(budget__session_id=self.academic_session_id)
            except Exception:
                pass

        return qs

    def _salary_before_qs(self) -> QuerySet:
        qs = SalaryInvoice.objects.all()

        if self.date_from:
            qs = qs.filter(issued_date__lt=self.date_from)
        else:
            qs = qs.none()

        if self.academic_session_id:
            try:
                qs = qs.filter(budget__session_id=self.academic_session_id)
            except Exception:
                pass

        return qs

    # ───────────────────────── income classification ─────────────────────────

    def recognized_income_qs(self) -> QuerySet:
        """
        Invoice-linked receipts only.
        """
        return self._receipt_qs().filter(invoice__isnull=False)

    def advance_inflow_qs(self) -> QuerySet:
        """
        Wallet topups / advance inflows.
        In current design these are Receipt rows with invoice=None.
        """
        return self._receipt_qs().filter(invoice__isnull=True)

    def recognized_income_before_qs(self) -> QuerySet:
        return self._receipt_before_qs().filter(invoice__isnull=False)

    def advance_inflow_before_qs(self) -> QuerySet:
        return self._receipt_before_qs().filter(invoice__isnull=True)

    # ───────────────────────── outflows ─────────────────────────

    def payroll_outflows_qs(self) -> QuerySet:
        return self._salary_qs()

    def payroll_outflows_before_qs(self) -> QuerySet:
        return self._salary_before_qs()

    def operational_outflows_amount(self) -> Decimal:
        """
        Best-effort pull from expenditures app.
        """
        try:
            Expenditure = apps.get_model("expenditures", "Expenditure")
            SheetStatus = apps.get_model("expenditures", "SheetStatus")
        except Exception:
            return Decimal("0.00")

        try:
            approved_states = []
            for name in ("APPROVED", "PURCHASED"):
                val = getattr(SheetStatus, name, None)
                if val is not None:
                    approved_states.append(val)

            qs = Expenditure.objects.all()

            if self.date_from:
                qs = qs.filter(sheet__date__gte=self.date_from)
            if self.date_to:
                qs = qs.filter(sheet__date__lte=self.date_to)

            if self.academic_session_id:
                try:
                    qs = qs.filter(sheet__budget__session_id=self.academic_session_id)
                except Exception:
                    pass

            if approved_states:
                qs = qs.filter(sheet__status__in=approved_states)

            return _sum(qs, "total_cost")
        except Exception:
            logger.exception("Failed computing operational outflows")
            return Decimal("0.00")

    def operational_outflows_before_amount(self) -> Decimal:
        try:
            Expenditure = apps.get_model("expenditures", "Expenditure")
            SheetStatus = apps.get_model("expenditures", "SheetStatus")
        except Exception:
            return Decimal("0.00")

        if not self.date_from:
            return Decimal("0.00")

        try:
            approved_states = []
            for name in ("APPROVED", "PURCHASED"):
                val = getattr(SheetStatus, name, None)
                if val is not None:
                    approved_states.append(val)

            qs = Expenditure.objects.filter(sheet__date__lt=self.date_from)

            if self.academic_session_id:
                try:
                    qs = qs.filter(sheet__budget__session_id=self.academic_session_id)
                except Exception:
                    pass

            if approved_states:
                qs = qs.filter(sheet__status__in=approved_states)

            return _sum(qs, "total_cost")
        except Exception:
            logger.exception("Failed computing historical operational outflows")
            return Decimal("0.00")

    def journal_outflows_amount(self) -> Decimal:
        """
        Optional journal-based money-out support.
        """
        if not JournalLine:
            return Decimal("0.00")

        try:
            qs = JournalLine.objects.all()

            if self.date_from:
                qs = qs.filter(entry__date__gte=self.date_from)
            if self.date_to:
                qs = qs.filter(entry__date__lte=self.date_to)

            if self.treasury_account_id:
                try:
                    qs = qs.filter(treasury_account_id=self.treasury_account_id)
                except Exception:
                    pass

            if self.academic_session_id:
                try:
                    qs = qs.filter(entry__session_id=self.academic_session_id)
                except Exception:
                    pass

            try:
                return _sum(qs, "credit")
            except Exception:
                return Decimal("0.00")
        except Exception:
            logger.exception("Failed computing journal outflows")
            return Decimal("0.00")

    def journal_outflows_before_amount(self) -> Decimal:
        if not JournalLine or not self.date_from:
            return Decimal("0.00")

        try:
            qs = JournalLine.objects.filter(entry__date__lt=self.date_from)

            if self.treasury_account_id:
                try:
                    qs = qs.filter(treasury_account_id=self.treasury_account_id)
                except Exception:
                    pass

            if self.academic_session_id:
                try:
                    qs = qs.filter(entry__session_id=self.academic_session_id)
                except Exception:
                    pass

            try:
                return _sum(qs, "credit")
            except Exception:
                return Decimal("0.00")
        except Exception:
            logger.exception("Failed computing historical journal outflows")
            return Decimal("0.00")

    # ───────────────────────── opening / closing ─────────────────────────

    def opening_balance(self) -> Decimal:
        """
        Opening balance =
        explicit opening balances (if any)
        + historical inflows before period
        - historical outflows before period
        """
        opening = Decimal("0.00")

        if OpeningBalanceLine:
            try:
                qs = OpeningBalanceLine.objects.all()

                if self.treasury_account_id:
                    try:
                        qs = qs.filter(treasury_account_id=self.treasury_account_id)
                    except Exception:
                        pass

                if self.academic_session_id:
                    try:
                        qs = qs.filter(batch__session_id=self.academic_session_id)
                    except Exception:
                        pass

                opening += _sum(qs, "amount")
            except Exception:
                logger.exception("Failed reading opening balance lines")

        if self.date_from:
            historical_in = _r2(
                _sum(self.recognized_income_before_qs(), "amount_paid")
                + _sum(self.advance_inflow_before_qs(), "amount_paid")
            )
            historical_out = _r2(
                _sum(self.payroll_outflows_before_qs(), "net_salary")
                + self.operational_outflows_before_amount()
                + self.journal_outflows_before_amount()
            )
            opening += _r2(historical_in - historical_out)

        return _r2(opening)

    def snapshot(self) -> LedgerSnapshot:
        recognized_income = _sum(self.recognized_income_qs(), "amount_paid")
        advance_inflows = _sum(self.advance_inflow_qs(), "amount_paid")
        payroll_outflows = _sum(self.payroll_outflows_qs(), "net_salary")
        operations_outflows = self.operational_outflows_amount()
        journal_outflows = self.journal_outflows_amount()

        total_cash_in = _r2(recognized_income + advance_inflows)
        total_cash_out = _r2(payroll_outflows + operations_outflows + journal_outflows)
        opening = self.opening_balance()
        closing = _r2(opening + total_cash_in - total_cash_out)

        return LedgerSnapshot(
            opening_balance=opening,
            recognized_income=recognized_income,
            advance_inflows=advance_inflows,
            total_cash_in=total_cash_in,
            payroll_outflows=payroll_outflows,
            operations_outflows=operations_outflows,
            journal_outflows=journal_outflows,
            total_cash_out=total_cash_out,
            closing_balance=closing,
        )

    # ───────────────────────── grouped summaries ─────────────────────────

    def revenue_by_payment_method(self) -> list[dict[str, Any]]:
        rows = (
            self.recognized_income_qs()
            .values("payment_method")
            .annotate(total=Coalesce(Sum("amount_paid", output_field=DECIMAL), DEC_ZERO))
            .order_by("payment_method")
        )
        return [
            {
                "payment_method": row["payment_method"] or "UNKNOWN",
                "total": _r2(row["total"]),
            }
            for row in rows
        ]

    def advances_by_payment_method(self) -> list[dict[str, Any]]:
        rows = (
            self.advance_inflow_qs()
            .values("payment_method")
            .annotate(total=Coalesce(Sum("amount_paid", output_field=DECIMAL), DEC_ZERO))
            .order_by("payment_method")
        )
        return [
            {
                "payment_method": row["payment_method"] or "UNKNOWN",
                "total": _r2(row["total"]),
            }
            for row in rows
        ]

    def revenue_by_session(self) -> list[dict[str, Any]]:
        rows = (
            self.recognized_income_qs()
            .values("invoice__session_id", "invoice__session__name")
            .annotate(total=Coalesce(Sum("amount_paid", output_field=DECIMAL), DEC_ZERO))
            .order_by("invoice__session__name")
        )
        return [
            {
                "session_id": row["invoice__session_id"],
                "session_name": row["invoice__session__name"] or "Unknown",
                "total": _r2(row["total"]),
            }
            for row in rows
        ]

    def payroll_by_budget(self) -> list[dict[str, Any]]:
        rows = (
            self.payroll_outflows_qs()
            .values("budget_id", "budget__name")
            .annotate(total=Coalesce(Sum("net_salary", output_field=DECIMAL), DEC_ZERO))
            .order_by("budget__name")
        )
        return [
            {
                "budget_id": row["budget_id"],
                "budget_name": row["budget__name"] or "Unknown",
                "total": _r2(row["total"]),
            }
            for row in rows
        ]

    def budget_usage_summary(self) -> list[dict[str, Any]]:
        """
        Useful for budget dashboard/report pages.
        """
        out: list[dict[str, Any]] = []
        qs = Budget.objects.select_related("session").order_by("-created_at")

        if self.academic_session_id:
            qs = qs.filter(session_id=self.academic_session_id)

        for b in qs:
            try:
                used = _r2(b.used)
                remaining = _r2(b.remaining)
            except Exception:
                used = Decimal("0.00")
                remaining = _r2(b.allocated_amount)

            out.append(
                {
                    "budget_id": b.id,
                    "budget_name": b.name,
                    "session_id": b.session_id,
                    "session_name": str(getattr(b.session, "name", b.session_id)),
                    "allocated_amount": _r2(b.allocated_amount),
                    "used": used,
                    "remaining": remaining,
                    "category": b.category,
                }
            )
        return out

    # ───────────────────────── row exports ─────────────────────────

    def export_rows(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []

        for r in self.recognized_income_qs().select_related("invoice", "invoice__student"):
            rows.append(
                {
                    "date": r.date_paid,
                    "type": "RECOGNIZED_INCOME",
                    "reference": r.receipt_number or r.transaction_reference or f"receipt-{r.pk}",
                    "description": f"Invoice receipt {getattr(r.invoice, 'invoice_number', '')}".strip(),
                    "inflow": _r2(r.amount_paid),
                    "outflow": Decimal("0.00"),
                    "payment_method": r.payment_method,
                }
            )

        for r in self.advance_inflow_qs():
            rows.append(
                {
                    "date": r.date_paid,
                    "type": "ADVANCE_INFLOW",
                    "reference": r.receipt_number or r.transaction_reference or f"receipt-{r.pk}",
                    "description": "Wallet / advance topup",
                    "inflow": _r2(r.amount_paid),
                    "outflow": Decimal("0.00"),
                    "payment_method": r.payment_method,
                }
            )

        for s in self.payroll_outflows_qs().select_related("staff", "budget"):
            staff_name = " ".join(
                x for x in [
                    getattr(s.staff, "firstname", ""),
                    getattr(s.staff, "middle_name", ""),
                    getattr(s.staff, "surname", ""),
                ] if x
            ).strip()

            rows.append(
                {
                    "date": s.issued_date,
                    "type": "PAYROLL_OUTFLOW",
                    "reference": f"salary-{s.pk}",
                    "description": f"Salary {staff_name}".strip(),
                    "inflow": Decimal("0.00"),
                    "outflow": _r2(s.net_salary),
                    "payment_method": "",
                }
            )

        rows.sort(key=lambda x: (x["date"] or date.min, x["type"], x["reference"]))
        return rows


# ───────────────────────── helper outputs ─────────────────────────

def ledger_summary(
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    treasury_account_id: int | None = None,
    revenue_stream_id: int | None = None,
    academic_session_id: int | None = None,
) -> dict[str, Any]:
    svc = LedgerService(
        date_from=date_from,
        date_to=date_to,
        treasury_account_id=treasury_account_id,
        revenue_stream_id=revenue_stream_id,
        academic_session_id=academic_session_id,
    )
    snap = svc.snapshot()
    return {
        "snapshot": snap,
        "snapshot_dict": snap.as_dict(),
        "revenue_by_payment_method": svc.revenue_by_payment_method(),
        "advances_by_payment_method": svc.advances_by_payment_method(),
        "revenue_by_session": svc.revenue_by_session(),
        "payroll_by_budget": svc.payroll_by_budget(),
        "budget_usage_summary": svc.budget_usage_summary(),
    }


def ledger_summary_json(
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    treasury_account_id: int | None = None,
    revenue_stream_id: int | None = None,
    academic_session_id: int | None = None,
) -> JsonResponse:
    data = ledger_summary(
        date_from=date_from,
        date_to=date_to,
        treasury_account_id=treasury_account_id,
        revenue_stream_id=revenue_stream_id,
        academic_session_id=academic_session_id,
    )

    payload = {
        "snapshot": data["snapshot_dict"],
        "revenue_by_payment_method": [
            {"payment_method": x["payment_method"], "total": str(x["total"])}
            for x in data["revenue_by_payment_method"]
        ],
        "advances_by_payment_method": [
            {"payment_method": x["payment_method"], "total": str(x["total"])}
            for x in data["advances_by_payment_method"]
        ],
        "revenue_by_session": [
            {
                "session_id": x["session_id"],
                "session_name": x["session_name"],
                "total": str(x["total"]),
            }
            for x in data["revenue_by_session"]
        ],
        "payroll_by_budget": [
            {
                "budget_id": x["budget_id"],
                "budget_name": x["budget_name"],
                "total": str(x["total"]),
            }
            for x in data["payroll_by_budget"]
        ],
        "budget_usage_summary": [
            {
                "budget_id": x["budget_id"],
                "budget_name": x["budget_name"],
                "session_id": x["session_id"],
                "session_name": x["session_name"],
                "allocated_amount": str(x["allocated_amount"]),
                "used": str(x["used"]),
                "remaining": str(x["remaining"]),
                "category": x["category"],
            }
            for x in data["budget_usage_summary"]
        ],
    }
    return JsonResponse(payload)


def ledger_csv_response(
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    treasury_account_id: int | None = None,
    revenue_stream_id: int | None = None,
    academic_session_id: int | None = None,
    filename: str = "finance_ledger.csv",
) -> HttpResponse:
    svc = LedgerService(
        date_from=date_from,
        date_to=date_to,
        treasury_account_id=treasury_account_id,
        revenue_stream_id=revenue_stream_id,
        academic_session_id=academic_session_id,
    )
    rows = svc.export_rows()

    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["Date", "Type", "Reference", "Description", "Inflow", "Outflow", "Payment Method"])

    for row in rows:
        writer.writerow(
            [
                row["date"],
                row["type"],
                row["reference"],
                row["description"],
                f"{_r2(row['inflow']):.2f}",
                f"{_r2(row['outflow']):.2f}",
                row["payment_method"],
            ]
        )

    response = HttpResponse(out.getvalue(), content_type="text/csv")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response