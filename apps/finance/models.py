# -*- coding: utf-8 -*-
"""
apps/finance/models.py – updated (Apr 2026)

Single source of truth for:
- Budgeting
- Payroll / salary approvals
- School fees
- Invoicing / receipts
- Student wallet / credit
- Uniforms

Key design
----------
- StudentAccount.credit_balance is the wallet source of truth
- WalletEntry is immutable audit trail for wallet changes
- Receipt is payment audit trail
- AdvanceReceipt is a wallet topup event and mirrors to Receipt(invoice=None)
- Overpayment on invoice-attached non-credit receipts is split automatically:
    applied part stays on Receipt
    excess becomes AdvanceReceipt (wallet topup)
- Salary approvals auto-sync using fingerprint

Note
----
This file intentionally keeps business flow compatible with a service-driven
allocator design:
- CREDIT receipts may be created by services after wallet pre-debit
- To avoid double-debit, tx refs like AUTO-CREDIT / WALLET are treated as
  service-predebited credit receipts
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from typing import Final

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import (
    Q,
    F,
    Sum,
    Value,
    CheckConstraint,
    UniqueConstraint,
    Index,
    DecimalField,
)
from django.db.models.functions import Coalesce
from django.db.models.signals import post_delete, post_save, pre_delete
from django.dispatch import receiver
from django.utils import timezone

from apps.corecode.models import AcademicSession, AcademicTerm, Installment, StudentClass
from apps.staffs.models import Staff
from apps.students.models import Student

logger = logging.getLogger(__name__)

# ───────────────────────── constants / helpers ─────────────────────────

DEC2: Final = Decimal("0.01")
DECIMAL16: DecimalField = DecimalField(max_digits=16, decimal_places=2)
DEC_ZERO = Value(Decimal("0.00"), output_field=DECIMAL16)

SERVICE_PREDEBIT_TXREFS: Final[set[str]] = {"AUTO-CREDIT", "WALLET"}


def _to_dec(v) -> Decimal:
    if v is None:
        return Decimal("0.00")
    if isinstance(v, Decimal):
        return v
    try:
        return Decimal(str(v))
    except Exception:
        return Decimal("0.00")


def _r2(v) -> Decimal:
    return _to_dec(v).quantize(DEC2, ROUND_HALF_UP)


def _txref_norm(v: str | None) -> str:
    return str(v or "").strip().upper()


# ───────────────────────── 1) BUDGET ─────────────────────────

class BudgetCategory(models.TextChoices):
    ANNUAL = "ANNUAL", "Annual"
    MONTHLY = "MONTHLY", "Monthly"
    TERM = "TERM", "Per Term"
    SEASONAL = "SEASONAL", "Seasonal"


class BudgetQuerySet(models.QuerySet):
    def for_session(self, session: AcademicSession | int):
        sid = getattr(session, "id", session)
        return self.filter(session_id=sid)

    def by_category(self, category: str):
        return self.filter(category=category)


@dataclass(frozen=True)
class BudgetUsage:
    salaries: Decimal = Decimal("0.00")
    expenses: Decimal = Decimal("0.00")
    seasonal_purchases: Decimal = Decimal("0.00")
    kitchen_purchases: Decimal = Decimal("0.00")
    processing_fees: Decimal = Decimal("0.00")

    @property
    def operations(self) -> Decimal:
        return (
            (self.expenses or Decimal("0.00"))
            + (self.seasonal_purchases or Decimal("0.00"))
            + (self.kitchen_purchases or Decimal("0.00"))
            + (self.processing_fees or Decimal("0.00"))
        )

    @property
    def total(self) -> Decimal:
        return (self.salaries or Decimal("0.00")) + self.operations


class Budget(models.Model):
    objects: BudgetQuerySet = BudgetQuerySet.as_manager()

    name = models.CharField(max_length=80)
    category = models.CharField(
        max_length=10,
        choices=BudgetCategory.choices,
        default=BudgetCategory.ANNUAL,
    )
    allocated_amount = models.DecimalField(max_digits=14, decimal_places=2)
    session = models.ForeignKey(AcademicSession, on_delete=models.PROTECT)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            CheckConstraint(check=Q(allocated_amount__gt=0), name="budget_allocated_positive"),
            UniqueConstraint(fields=["session", "name"], name="uniq_budget_name_per_session"),
        ]
        indexes = [
            Index(fields=["session", "category"]),
            Index(fields=["-created_at"]),
        ]

    def __str__(self) -> str:  # pragma: no cover
        return f"{self.name} • {self.get_category_display()} • {self.session}"

    def usage_parts(self) -> BudgetUsage:
        total_salaries = self.salary_invoices.aggregate(
            t=Coalesce(Sum("net_salary", output_field=DECIMAL16), DEC_ZERO)
        )["t"] or Decimal("0.00")

        exp = seas = kit = proc = Decimal("0.00")
        try:
            from expenditures.models import (
                Expenditure,
                SeasonalPurchase,
                KitchenPurchaseLine,
                ProcessingBatch,
                SheetStatus,
            )

            exp = (
                Expenditure.objects.filter(
                    sheet__budget=self,
                    sheet__status__in=[SheetStatus.APPROVED, SheetStatus.PURCHASED],
                ).aggregate(t=Coalesce(Sum("total_cost", output_field=DECIMAL16), DEC_ZERO))["t"]
                or Decimal("0.00")
            )
            seas = (
                SeasonalPurchase.objects.filter(budget=self)
                .aggregate(t=Coalesce(Sum("total_cost", output_field=DECIMAL16), DEC_ZERO))["t"]
                or Decimal("0.00")
            )
            kit = (
                KitchenPurchaseLine.objects.filter(sheet__budget=self)
                .aggregate(t=Coalesce(Sum("total_cost", output_field=DECIMAL16), DEC_ZERO))["t"]
                or Decimal("0.00")
            )
            proc = (
                ProcessingBatch.objects.filter(sheet__budget=self)
                .aggregate(t=Coalesce(Sum("processing_fee", output_field=DECIMAL16), DEC_ZERO))["t"]
                or Decimal("0.00")
            )
        except Exception:
            pass

        return BudgetUsage(
            salaries=_r2(total_salaries),
            expenses=_r2(exp),
            seasonal_purchases=_r2(seas),
            kitchen_purchases=_r2(kit),
            processing_fees=_r2(proc),
        )

    @property
    def used(self) -> Decimal:
        return self.usage_parts().total

    @property
    def remaining(self) -> Decimal:
        return _r2(_to_dec(self.allocated_amount) - self.used)

    @property
    def progress_pct(self) -> float:
        alloc = _to_dec(self.allocated_amount)
        return float((self.used / alloc * 100) if alloc > 0 else 0.0)

    def can_spend(self, amount: Decimal) -> bool:
        amt = _to_dec(amount)
        return amt > 0 and amt <= self.remaining


# ───────────────────────── 2) PAYROLL ─────────────────────────

class SalaryInvoice(models.Model):
    budget = models.ForeignKey(Budget, on_delete=models.PROTECT, related_name="salary_invoices")
    staff = models.ForeignKey(Staff, on_delete=models.CASCADE, related_name="salary_invoices")

    month = models.DateField(default=date.today)  # normalized to day=1 on save
    issued_date = models.DateField(default=date.today)

    basic_salary = models.DecimalField(max_digits=12, decimal_places=2)
    special_allowance = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    allowance = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    paye_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    gross_salary = models.DecimalField(max_digits=12, decimal_places=2, editable=False, default=0)
    nssf_amount = models.DecimalField(max_digits=12, decimal_places=2, editable=False, default=0)
    wcf_amount = models.DecimalField(max_digits=12, decimal_places=2, editable=False, default=0)
    helsb_amount = models.DecimalField(max_digits=12, decimal_places=2, editable=False, default=0)
    net_salary = models.DecimalField(max_digits=12, decimal_places=2, editable=False, default=0)
    total_given_salary = models.DecimalField(max_digits=12, decimal_places=2, editable=False, default=0)

    remarks = models.TextField(blank=True)

    class Meta:
        ordering = ["-month", "-issued_date"]
        constraints = [
            CheckConstraint(check=Q(basic_salary__gt=0), name="slip_basic_positive"),
            CheckConstraint(check=Q(paye_amount__gte=0), name="slip_paye_nonneg"),
            UniqueConstraint(fields=["staff", "month"], name="uniq_staff_calendar_month"),
        ]
        indexes = [Index(fields=["-issued_date", "staff"])]

    NSSF_RATE: Decimal = Decimal("0.10")
    WCF_RATE: Decimal = Decimal("0.00")

    def recalc_from_deductions(self) -> None:
        gross = _r2(_to_dec(self.basic_salary) + _to_dec(self.special_allowance) + _to_dec(self.allowance))
        nssf = _r2(gross * self.NSSF_RATE)
        wcf = _r2(gross * self.WCF_RATE)

        helsb_rate = _to_dec(getattr(self.staff, "helsb_rate_as_decimal", Decimal("0.00")))
        has_helsb = bool(getattr(self.staff, "has_helsb", False))
        helsb = _r2(gross * helsb_rate) if has_helsb and helsb_rate > 0 else Decimal("0.00")

        ded_total = self.deductions.aggregate(
            t=Coalesce(Sum("amount", output_field=DECIMAL16), DEC_ZERO)
        )["t"] or Decimal("0.00")

        net = _r2(gross - nssf - wcf - _to_dec(self.paye_amount) - helsb - _to_dec(ded_total))

        self.gross_salary = gross
        self.nssf_amount = nssf
        self.wcf_amount = wcf
        self.helsb_amount = helsb
        self.net_salary = net
        self.total_given_salary = net

        super().save(
            update_fields=[
                "gross_salary",
                "nssf_amount",
                "wcf_amount",
                "helsb_amount",
                "net_salary",
                "total_given_salary",
            ]
        )

    def fingerprint(self) -> str:
        extra = self.deductions.aggregate(
            t=Coalesce(Sum("amount", output_field=DECIMAL16), DEC_ZERO)
        )["t"] or Decimal("0.00")

        payload = "|".join(
            [
                str(_to_dec(self.basic_salary)),
                str(_to_dec(self.special_allowance)),
                str(_to_dec(self.allowance)),
                str(_to_dec(self.paye_amount)),
                str(_to_dec(self.gross_salary)),
                str(_to_dec(self.nssf_amount)),
                str(_to_dec(self.wcf_amount)),
                str(_to_dec(self.helsb_amount)),
                str(_to_dec(self.net_salary)),
                str(_to_dec(extra)),
            ]
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def save(self, *args, **kwargs):
        if self.month:
            self.month = self.month.replace(day=1)
        super().save(*args, **kwargs)
        try:
            self.recalc_from_deductions()
        except Exception:  # pragma: no cover
            logger.exception("Failed to recalc salary slip %s on save", self.pk)

    def __str__(self):  # pragma: no cover
        return f"{self.staff} – {self.month:%b %Y}"


class Deduction(models.Model):
    salary_invoice = models.ForeignKey(SalaryInvoice, on_delete=models.CASCADE, related_name="deductions")
    reason = models.CharField(max_length=200)
    amount = models.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        ordering = ["salary_invoice_id", "id"]
        constraints = [
            CheckConstraint(check=Q(amount__gte=0), name="deduction_nonneg"),
        ]

    def __str__(self):  # pragma: no cover
        return f"{self.reason} – {self.amount:,.0f}"


@receiver([post_save, post_delete], sender=Deduction, dispatch_uid="finance.recalc_slip_totals_v3")
def _refresh_parent_slip(sender, instance: Deduction, **_):
    try:
        with transaction.atomic():
            instance.salary_invoice.recalc_from_deductions()
    except Exception:  # pragma: no cover
        logger.exception("Failed to recalc salary slip %s", instance.salary_invoice_id)


class SalaryApprovalStatus(models.TextChoices):
    PENDING = "P", "Pending"
    APPROVED = "A", "Approved"
    REJECTED = "R", "Rejected"


class SalaryApproval(models.Model):
    invoice = models.ForeignKey(SalaryInvoice, on_delete=models.CASCADE, related_name="approvals")
    approver = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="salary_approvals",
    )
    role_hint = models.CharField(max_length=32, blank=True)
    status = models.CharField(
        max_length=1,
        choices=SalaryApprovalStatus.choices,
        default=SalaryApprovalStatus.PENDING,
    )
    comment = models.CharField(max_length=250, blank=True)
    decided_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    slip_fingerprint = models.CharField(max_length=64, blank=True, default="")

    class Meta:
        constraints = [
            UniqueConstraint(fields=["invoice", "approver"], name="uniq_invoice_approver"),
        ]
        indexes = [
            Index(fields=["approver", "status"]),
            Index(fields=["invoice"]),
        ]

    def __str__(self):  # pragma: no cover
        return f"Approval({self.get_status_display()}) • {self.invoice}"


def _user_for_staff_safe(staff_obj: Staff):
    try:
        from accounts.utils import user_for_staff  # type: ignore
        return user_for_staff(staff_obj)
    except Exception:
        return None


@receiver(post_save, sender=SalaryInvoice, dispatch_uid="finance.salary_invoice.saved_v7")
def _sync_salary_approval_fp(sender, instance: SalaryInvoice, created: bool, **_):
    fp = instance.fingerprint()
    user = _user_for_staff_safe(instance.staff)
    appr = SalaryApproval.objects.filter(invoice=instance).first()

    if not appr:
        if user:
            try:
                SalaryApproval.objects.create(
                    invoice=instance,
                    approver=user,
                    role_hint=getattr(user, "__class__", type("_", (), {})).__name__,
                    slip_fingerprint=fp,
                )
            except Exception:
                logger.exception("Failed creating SalaryApproval for invoice %s", instance.pk)
        return

    to_update: list[str] = []

    if user and appr.approver_id != getattr(user, "id", None):
        appr.approver = user
        to_update.append("approver")

    if (appr.slip_fingerprint or "") != fp:
        if appr.status != SalaryApprovalStatus.PENDING:
            note = f"Auto-reset on change {timezone.now():%Y-%m-%d %H:%M}"
            appr.status = SalaryApprovalStatus.PENDING
            appr.decided_at = None
            appr.comment = ((appr.comment or "") + ("\n" if appr.comment else "") + note)[:250]
            to_update.extend(["status", "decided_at", "comment"])

        appr.slip_fingerprint = fp
        to_update.append("slip_fingerprint")

    if to_update:
        appr.save(update_fields=to_update)


# ───────────────────────── 3) SCHOOL FEES ─────────────────────────

class SchoolFees(models.Model):
    session = models.ForeignKey(AcademicSession, on_delete=models.CASCADE, related_name="school_fees")
    category = models.CharField(max_length=50)
    annual_amount = models.IntegerField()

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["session__name", "category"]
        constraints = [
            CheckConstraint(check=Q(annual_amount__gt=0), name="fees_positive"),
            UniqueConstraint(fields=["session", "category"], name="uniq_schoolfees_session_category"),
        ]
        indexes = [Index(fields=["session", "category"])]

    def installment_amount(self) -> int:
        cnt = Installment.objects.count() or 1
        return int(self.annual_amount // cnt)

    def __str__(self):  # pragma: no cover
        return f"{self.session} – {self.category} : {self.annual_amount:,} TZS"


# ───────────────────────── 4) WALLET / INVOICING / RECEIPTS ─────────────────────────

class PaymentPlan(models.TextChoices):
    INSTALLMENT = "INST", "Per Installment"
    HALF_YEAR = "HALF", "Half Year"
    FULL_YEAR = "FULL", "Full Year"


class WalletEntryKind(models.TextChoices):
    TOPUP = "TOPUP", "Top-up"
    APPLY = "APPLY", "Applied to invoice"
    REFUND = "REFUND", "Refund"
    ADJUST = "ADJUST", "Adjustment"


class WalletDirection(models.TextChoices):
    IN = "IN", "In"
    OUT = "OUT", "Out"


class StudentAccount(models.Model):
    """
    Wallet source of truth per student.

    Every balance mutation should go through apply_delta_locked().
    """
    student = models.OneToOneField(Student, on_delete=models.CASCADE, related_name="account")
    credit_balance = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            Index(fields=["student"]),
            Index(fields=["-updated_at"]),
        ]

    def __str__(self):  # pragma: no cover
        return f"{self.student} • wallet {self.credit_balance:,.0f}"

    @staticmethod
    def get_or_create_locked(student: Student) -> "StudentAccount":
        try:
            return StudentAccount.objects.select_for_update().get(student=student)
        except StudentAccount.DoesNotExist:
            acc, _ = StudentAccount.objects.get_or_create(
                student=student,
                defaults={"credit_balance": Decimal("0.00")},
            )
            return StudentAccount.objects.select_for_update().get(pk=acc.pk)

    def apply_delta_locked(
        self,
        delta: Decimal,
        *,
        kind: str,
        direction: str,
        invoice_id: int | None = None,
        receipt_id: int | None = None,
        advance_receipt_id: int | None = None,
        reference: str = "",
        note: str = "",
        created_by: Staff | None = None,
    ) -> None:
        delta = _r2(delta)
        if delta == 0:
            return

        new_balance = _r2(_to_dec(self.credit_balance) + delta)
        if new_balance < 0:
            raise ValidationError("Insufficient wallet credit.")

        self.credit_balance = new_balance
        self.save(update_fields=["credit_balance", "updated_at"])

        WalletEntry.objects.create(
            account=self,
            student_id=self.student_id,
            kind=kind,
            direction=direction,
            amount=_r2(abs(delta)),
            balance_after=new_balance,
            invoice_id=invoice_id,
            receipt_id=receipt_id,
            advance_receipt_id=advance_receipt_id,
            reference=(reference or "")[:120],
            note=(note or "")[:240],
            created_by=created_by,
        )

    def add_credit(
        self,
        amount: Decimal,
        *,
        invoice_id: int | None = None,
        receipt_id: int | None = None,
        advance_receipt_id: int | None = None,
        reference: str = "",
        note: str = "",
        created_by: Staff | None = None,
        kind: str = WalletEntryKind.TOPUP,
    ) -> None:
        amount = _r2(amount)
        if amount <= 0:
            return
        self.apply_delta_locked(
            amount,
            kind=kind,
            direction=WalletDirection.IN,
            invoice_id=invoice_id,
            receipt_id=receipt_id,
            advance_receipt_id=advance_receipt_id,
            reference=reference,
            note=note,
            created_by=created_by,
        )

    def use_credit(
        self,
        amount: Decimal,
        *,
        invoice_id: int | None = None,
        receipt_id: int | None = None,
        advance_receipt_id: int | None = None,
        reference: str = "",
        note: str = "",
        created_by: Staff | None = None,
        kind: str = WalletEntryKind.APPLY,
    ) -> None:
        amount = _r2(amount)
        if amount <= 0:
            return
        self.apply_delta_locked(
            -amount,
            kind=kind,
            direction=WalletDirection.OUT,
            invoice_id=invoice_id,
            receipt_id=receipt_id,
            advance_receipt_id=advance_receipt_id,
            reference=reference,
            note=note,
            created_by=created_by,
        )


@receiver(post_save, sender=Student, dispatch_uid="finance.student.ensure_account_v4")
def _ensure_student_account(sender, instance: Student, **_):
    try:
        StudentAccount.objects.get_or_create(student=instance)
    except Exception:
        logger.exception("Failed ensuring StudentAccount for student %s", instance.pk)


class WalletEntry(models.Model):
    """
    Immutable audit trail of wallet movement.
    """
    account = models.ForeignKey(StudentAccount, on_delete=models.CASCADE, related_name="entries")
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name="wallet_entries")

    kind = models.CharField(max_length=10, choices=WalletEntryKind.choices)
    direction = models.CharField(max_length=3, choices=WalletDirection.choices)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    balance_after = models.DecimalField(max_digits=12, decimal_places=2)

    invoice = models.ForeignKey(
        "finance.Invoice",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="wallet_entries",
    )
    receipt = models.ForeignKey(
        "finance.Receipt",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="wallet_entries",
    )
    advance_receipt = models.ForeignKey(
        "finance.AdvanceReceipt",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="wallet_entries",
    )

    reference = models.CharField(max_length=120, blank=True)
    note = models.CharField(max_length=240, blank=True)

    created_by = models.ForeignKey(
        Staff,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="wallet_entries",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            CheckConstraint(check=Q(amount__gt=0), name="walletentry_amt_positive"),
        ]
        indexes = [
            Index(fields=["student", "-created_at"]),
            Index(fields=["account", "-created_at"]),
            Index(fields=["kind", "-created_at"]),
        ]

    def __str__(self):  # pragma: no cover
        return f"{self.student} • {self.kind} • {self.direction} {self.amount}"


class InvoiceQuerySet(models.QuerySet):
    def open(self):
        return self.filter(is_closed=False)


class Invoice(models.Model):
    STATUS = (
        ("draft", "Draft"),
        ("active", "Active"),
        ("closed", "Closed"),
    )

    objects = InvoiceQuerySet.as_manager()

    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name="invoices")
    session = models.ForeignKey(AcademicSession, on_delete=models.CASCADE, related_name="invoices")
    installment = models.ForeignKey(Installment, on_delete=models.CASCADE, related_name="invoices")
    class_for = models.ForeignKey(StudentClass, on_delete=models.SET_NULL, null=True, editable=False)
    school_fees = models.ForeignKey(SchoolFees, on_delete=models.PROTECT, related_name="invoices")

    payment_plan = models.CharField(max_length=5, choices=PaymentPlan.choices, default=PaymentPlan.INSTALLMENT)
    invoice_number = models.CharField(max_length=50, unique=True, blank=True)

    invoice_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    due_date = models.DateField(default=timezone.localdate)
    notes = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=STATUS, default="draft")
    is_closed = models.BooleanField(default=False, editable=False)

    balance_from_previous_install = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
        editable=False,
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "student__surname"]
        constraints = [
            CheckConstraint(check=Q(invoice_amount__gt=0), name="inv_amount_positive"),
            UniqueConstraint(fields=["student", "session", "installment"], name="unique_invoice_per_installment"),
        ]
        indexes = [
            Index(fields=["student", "session", "installment"]),
            Index(fields=["is_closed"]),
            Index(fields=["status"]),
        ]

    def expected_amount(self) -> Decimal:
        items_total = self.items.aggregate(
            t=Coalesce(Sum("amount", output_field=DECIMAL16), DEC_ZERO)
        )["t"]
        items_total = _r2(items_total or Decimal("0.00"))
        if items_total > 0:
            return items_total
        return _r2(self.invoice_amount)

    def amount_paid(self) -> Decimal:
        paid = self.receipts.aggregate(
            t=Coalesce(Sum("amount_paid", output_field=DECIMAL16), DEC_ZERO)
        )["t"]
        return _r2(paid or Decimal("0.00"))

    def credit_applied(self) -> Decimal:
        v = self.receipts.filter(payment_method="CREDIT").aggregate(
            t=Coalesce(Sum("amount_paid", output_field=DECIMAL16), DEC_ZERO)
        )["t"]
        return _r2(v or Decimal("0.00"))

    def balance(self) -> Decimal:
        return _r2(self.expected_amount() - self.amount_paid())

    def wallet_balance(self) -> Decimal:
        acc, _ = StudentAccount.objects.get_or_create(student=self.student)
        return _r2(acc.credit_balance)

    def _update_status(self) -> None:
        bal = self.balance()
        new_status = "closed" if bal <= 0 else "active"
        changed = (self.status != new_status) or (self.is_closed != (bal <= 0))
        self.status = new_status
        self.is_closed = (bal <= 0)
        if changed:
            super().save(update_fields=["status", "is_closed"])

    def allocate_payment(
        self,
        amount: Decimal,
        *,
        date=None,
        payment_method: str = "CASH",
        transaction_reference: str = "",
        comment: str = "",
        received_by: Staff | None = None,
    ) -> Decimal:
        """
        Compatibility helper for allocator/services.
        Receipt.save() handles overpayment split if necessary.
        """
        amount = _r2(amount)
        if amount <= 0:
            return Decimal("0.00")

        Receipt.objects.create(
            invoice=self,
            amount_paid=amount,
            date_paid=(date or timezone.localdate()),
            payment_method=payment_method,
            transaction_reference=transaction_reference or "",
            comment=comment or "",
            received_by=received_by,
        )
        return Decimal("0.00")

    def clean(self):
        if _to_dec(self.invoice_amount) <= 0:
            raise ValidationError({"invoice_amount": "Invoice amount must be positive."})

    def save(self, *args, **kwargs):
        is_new = self.pk is None

        if not self.class_for_id and getattr(self.student, "current_class", None):
            self.class_for = self.student.current_class

        super().full_clean()
        super().save(*args, **kwargs)

        if is_new and not self.invoice_number:
            yr = (self.created_at or timezone.now()).year
            self.invoice_number = f"INV-{yr}-{self.student_id}-{self.pk:07d}"
            super().save(update_fields=["invoice_number"])

        try:
            self._update_status()
        except Exception:  # pragma: no cover
            logger.exception("Failed to update status for invoice %s", self.pk)

    def __str__(self):  # pragma: no cover
        return self.invoice_number or f"Invoice#{self.pk}"


class InvoiceItem(models.Model):
    CATEGORY = (
        ("TUITION", "Tuition"),
        ("TRANSPORT", "Transport"),
        ("UNIFORM", "Uniform"),
        ("OTHER", "Other"),
    )

    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="items")
    description = models.CharField(max_length=200)
    category = models.CharField(max_length=20, choices=CATEGORY, default="TUITION")
    quantity = models.PositiveIntegerField(default=1)
    unit_price = models.DecimalField(max_digits=12, decimal_places=2)
    amount = models.DecimalField(max_digits=12, decimal_places=2, editable=False, default=0)

    class Meta:
        ordering = ["invoice_id", "description"]
        constraints = [
            CheckConstraint(check=Q(quantity__gt=0), name="invitem_qty_positive"),
            CheckConstraint(check=Q(unit_price__gt=0), name="invitem_price_positive"),
        ]

    def save(self, *args, **kwargs):
        self.amount = _r2(_to_dec(self.quantity) * _to_dec(self.unit_price))
        super().save(*args, **kwargs)

    def __str__(self):  # pragma: no cover
        return f"{self.description} – {self.amount:,.0f}"


class Receipt(models.Model):
    """
    Payment receipt.

    Rules
    -----
    - non-CREDIT + invoice:
        if overpaid, applied part stays here and excess becomes AdvanceReceipt
    - CREDIT:
        must be attached to an invoice
        may debit wallet here unless service already pre-debited it
    """

    PAYMENT_METHOD = [
        ("NMB_BANK", "NMB Bank"),
        ("CRDB_BANK", "CRDB Bank"),
        ("MOBILE", "Mobile Payment"),
        ("CASH", "Cash"),
        ("CREDIT", "Student Credit (auto)"),
    ]

    invoice = models.ForeignKey(
        Invoice,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="receipts",
    )
    receipt_number = models.CharField(max_length=50, unique=True, blank=True)
    amount_paid = models.DecimalField(max_digits=11, decimal_places=2)
    date_paid = models.DateField(default=timezone.localdate)
    payment_method = models.CharField(max_length=20, choices=PAYMENT_METHOD)
    transaction_reference = models.CharField(max_length=100, blank=True)
    comment = models.CharField(max_length=200, blank=True)
    received_by = models.ForeignKey(
        Staff,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="received_receipts",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-date_paid", "-id"]
        constraints = [
            CheckConstraint(check=Q(amount_paid__gt=0), name="receipt_amt_positive"),
            CheckConstraint(check=Q(amount_paid__lte=Decimal("999999999.99")), name="receipt_amt_ceiling"),
        ]
        indexes = [
            Index(fields=["invoice", "date_paid"]),
            Index(fields=["payment_method", "-date_paid"]),
        ]

    def clean(self):
        amt = _to_dec(self.amount_paid)
        if amt <= 0:
            raise ValidationError("Amount paid must be positive.")

        if self.payment_method == "CREDIT" and not self.invoice_id:
            raise ValidationError("Credit receipt must be attached to an invoice.")

        if self.pk is None and self.invoice_id and self.payment_method != "CREDIT":
            try:
                inv = Invoice.objects.get(pk=self.invoice_id)
                if inv.balance() <= 0:
                    raise ValidationError(
                        "Invoice is already settled. Use advance payment (wallet topup) instead."
                    )
            except Invoice.DoesNotExist:
                pass

    def _resolve_credit_students(self, old: "Receipt | None") -> tuple[Student | None, Student | None]:
        old_student = None
        new_student = None

        if old and old.payment_method == "CREDIT" and old.invoice_id:
            inv_old = Invoice.objects.filter(pk=old.invoice_id).select_related("student").first()
            old_student = inv_old.student if inv_old else None

        if self.payment_method == "CREDIT" and self.invoice_id:
            inv_new = Invoice.objects.filter(pk=self.invoice_id).select_related("student").first()
            new_student = inv_new.student if inv_new else None

        return old_student, new_student

    def _credit_create_should_debit_wallet(self) -> bool:
        if self.payment_method != "CREDIT":
            return False
        return _txref_norm(self.transaction_reference) not in SERVICE_PREDEBIT_TXREFS

    def _wallet_debit(self, student: Student, amount: Decimal, *, invoice_id: int | None, note: str) -> None:
        amount = _r2(amount)
        if amount <= 0:
            return
        acc = StudentAccount.get_or_create_locked(student)
        acc.use_credit(
            amount,
            invoice_id=invoice_id,
            receipt_id=self.pk,
            reference=self.transaction_reference or "WALLET",
            note=note,
            created_by=self.received_by,
            kind=WalletEntryKind.APPLY,
        )

    def _wallet_refund(self, student: Student, amount: Decimal, *, invoice_id: int | None, note: str) -> None:
        amount = _r2(amount)
        if amount <= 0:
            return
        acc = StudentAccount.get_or_create_locked(student)
        acc.add_credit(
            amount,
            invoice_id=invoice_id,
            receipt_id=self.pk,
            reference=self.transaction_reference or "WALLET-REFUND",
            note=note,
            created_by=self.received_by,
            kind=WalletEntryKind.REFUND,
        )

    def _sync_overpayment_advance(self) -> None:
        """
        Keep at most one source advance linked to this receipt for overpayment.
        Works for both create and update of non-credit invoice-attached receipts.
        """
        if not self.invoice_id or self.payment_method == "CREDIT":
            return

        with transaction.atomic():
            inv = Invoice.objects.select_for_update().get(pk=self.invoice_id)
            original = _r2(self.amount_paid)

            other_paid = inv.receipts.exclude(pk=self.pk).aggregate(
                t=Coalesce(Sum("amount_paid", output_field=DECIMAL16), DEC_ZERO)
            )["t"] or Decimal("0.00")
            other_paid = _r2(other_paid)

            need = _r2(inv.expected_amount() - other_paid)
            if need <= 0 and original > 0:
                raise ValidationError("Invoice is already settled. Use advance payment (wallet topup).")

            applied = _r2(min(original, max(need, Decimal("0.00"))))
            excess = _r2(original - applied)

            if self.amount_paid != applied:
                self.amount_paid = applied
                super().save(update_fields=["amount_paid", "updated_at"])

            adv = AdvanceReceipt.objects.filter(source_receipt=self).first()

            if excess > 0:
                payload = dict(
                    student=inv.student,
                    amount_received=excess,
                    date_received=self.date_paid,
                    payment_method=self.payment_method,
                    transaction_ref=(self.transaction_reference or "")[:100],
                    comment=f"Excess from {self.receipt_number or self.pk} on {inv.invoice_number}"[:200],
                    received_by=self.received_by,
                    source_receipt=self,
                )
                if adv:
                    for k, v in payload.items():
                        setattr(adv, k, v)
                    adv.save()
                else:
                    AdvanceReceipt.objects.create(**payload)
            else:
                if adv:
                    adv.delete()

    def save(self, *args, **kwargs):
        is_new = self.pk is None
        old = None
        if not is_new:
            old = Receipt.objects.filter(pk=self.pk).only(
                "payment_method",
                "amount_paid",
                "invoice_id",
                "transaction_reference",
            ).first()

        old_is_credit = bool(old and old.payment_method == "CREDIT")
        new_is_credit = self.payment_method == "CREDIT"

        # If changing away from a non-credit overpay receipt, clear any generated advances first.
        if old and old.payment_method != "CREDIT" and self.payment_method == "CREDIT":
            for adv in AdvanceReceipt.objects.filter(source_receipt=self):
                adv.delete()

        super().full_clean()

        with transaction.atomic():
            super().save(*args, **kwargs)

            if not self.receipt_number:
                yr = (self.date_paid or timezone.localdate()).year
                self.receipt_number = f"REC-{yr}-{self.pk:07d}"
                super().save(update_fields=["receipt_number"])

            # non-credit invoice-attached receipts: keep applied amount here, excess in wallet topup
            if self.invoice_id and self.payment_method != "CREDIT":
                if old_is_credit:
                    old_student, _ = self._resolve_credit_students(old)
                    if old_student:
                        self._wallet_refund(
                            old_student,
                            _r2(old.amount_paid),
                            invoice_id=old.invoice_id if old else None,
                            note=f"Wallet refund because receipt {self.receipt_number} changed from CREDIT",
                        )
                self._sync_overpayment_advance()
                return

            # credit logic
            old_student, new_student = self._resolve_credit_students(old)
            old_amt = _r2(old.amount_paid) if old_is_credit and old else Decimal("0.00")
            new_amt = _r2(self.amount_paid) if new_is_credit else Decimal("0.00")

            if is_new and new_is_credit:
                if not new_student:
                    raise ValidationError("Cannot resolve student for credit receipt.")
                if self._credit_create_should_debit_wallet():
                    self._wallet_debit(
                        new_student,
                        new_amt,
                        invoice_id=self.invoice_id,
                        note=f"Wallet used on receipt {self.receipt_number}",
                    )
                return

            if old_is_credit and not new_is_credit:
                if old_student:
                    self._wallet_refund(
                        old_student,
                        old_amt,
                        invoice_id=old.invoice_id if old else None,
                        note=f"Wallet refund because receipt {self.receipt_number} changed from CREDIT",
                    )
                return

            if not old_is_credit and new_is_credit:
                if not new_student:
                    raise ValidationError("Cannot resolve student for credit receipt.")
                self._wallet_debit(
                    new_student,
                    new_amt,
                    invoice_id=self.invoice_id,
                    note=f"Wallet used on updated receipt {self.receipt_number}",
                )
                return

            if old_is_credit and new_is_credit:
                if old_student and new_student and old_student.pk != new_student.pk:
                    self._wallet_refund(
                        old_student,
                        old_amt,
                        invoice_id=old.invoice_id if old else None,
                        note=f"Wallet refund because credit receipt {self.receipt_number} moved student",
                    )
                    self._wallet_debit(
                        new_student,
                        new_amt,
                        invoice_id=self.invoice_id,
                        note=f"Wallet debit because credit receipt {self.receipt_number} moved student",
                    )
                    WalletEntry.objects.filter(receipt_id=self.pk).update(invoice_id=self.invoice_id)
                    return

                student = new_student or old_student
                if not student:
                    raise ValidationError("Cannot resolve student for wallet adjustment.")

                delta = _r2(new_amt - old_amt)
                if delta > 0:
                    self._wallet_debit(
                        student,
                        delta,
                        invoice_id=self.invoice_id,
                        note=f"Wallet extra debit from receipt update {self.receipt_number}",
                    )
                elif delta < 0:
                    self._wallet_refund(
                        student,
                        abs(delta),
                        invoice_id=self.invoice_id or (old.invoice_id if old else None),
                        note=f"Wallet refund from receipt update {self.receipt_number}",
                    )

                if old and old.invoice_id != self.invoice_id:
                    WalletEntry.objects.filter(receipt_id=self.pk).update(invoice_id=self.invoice_id)

    def __str__(self):  # pragma: no cover
        return self.receipt_number or "<receipt>"


class AdvanceReceipt(models.Model):
    """
    Wallet topup event.

    - Adds to StudentAccount
    - Writes WalletEntry
    - Mirrors to Receipt(invoice=None) for cash ledger/reporting
    - Can optionally originate from an overpaid invoice receipt via source_receipt
    """
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name="advance_receipts")
    amount_received = models.DecimalField(max_digits=11, decimal_places=2)
    date_received = models.DateField(default=timezone.localdate)
    payment_method = models.CharField(max_length=20, choices=Receipt.PAYMENT_METHOD)
    transaction_ref = models.CharField(max_length=100, blank=True)
    comment = models.CharField(max_length=200, blank=True)
    received_by = models.ForeignKey(
        Staff,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="received_advances",
    )

    source_receipt = models.ForeignKey(
        "finance.Receipt",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="generated_advances",
    )
    linked_receipt = models.OneToOneField(
        "finance.Receipt",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="advance_source",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-date_received", "-id"]
        constraints = [
            CheckConstraint(check=Q(amount_received__gt=0), name="adv_amt_positive"),
        ]
        indexes = [
            Index(fields=["student", "date_received"]),
        ]

    def clean(self):
        if _to_dec(self.amount_received) <= 0:
            raise ValidationError("Amount received must be positive.")
        if self.payment_method == "CREDIT":
            raise ValidationError("Wallet topup cannot use CREDIT as payment method.")

    def _sync_linked_receipt(self) -> None:
        payload = dict(
            invoice=None,
            amount_paid=_r2(self.amount_received),
            date_paid=self.date_received,
            payment_method=self.payment_method,
            transaction_reference=(self.transaction_ref or "")[:100],
            comment=(f"Wallet topup: {self.student} | {self.comment}".strip()[:200]),
            received_by=self.received_by,
        )

        if self.linked_receipt_id:
            rec = Receipt.objects.get(pk=self.linked_receipt_id)
            for k, v in payload.items():
                setattr(rec, k, v)
            rec.save()
            self.linked_receipt = rec
        else:
            rec = Receipt.objects.create(**payload)
            self.linked_receipt = rec
            super().save(update_fields=["linked_receipt"])

    def save(self, *args, **kwargs):
        is_new = self.pk is None
        old = None
        if not is_new:
            old = AdvanceReceipt.objects.filter(pk=self.pk).only(
                "student_id",
                "amount_received",
                "linked_receipt_id",
            ).first()

        super().full_clean()

        with transaction.atomic():
            super().save(*args, **kwargs)

            old_student_id = getattr(old, "student_id", None)
            new_student_id = self.student_id
            old_amt = _r2(getattr(old, "amount_received", 0))
            new_amt = _r2(self.amount_received)

            if is_new:
                acc = StudentAccount.get_or_create_locked(self.student)
                acc.add_credit(
                    new_amt,
                    advance_receipt_id=self.pk,
                    reference=self.transaction_ref or "TOPUP",
                    note=f"Advance/topup {self.pk}",
                    created_by=self.received_by,
                    kind=WalletEntryKind.TOPUP,
                )
            else:
                if old_student_id == new_student_id:
                    delta = _r2(new_amt - old_amt)
                    if delta != 0:
                        acc = StudentAccount.get_or_create_locked(self.student)
                        if delta > 0:
                            acc.add_credit(
                                delta,
                                advance_receipt_id=self.pk,
                                reference=self.transaction_ref or "TOPUP",
                                note=f"Advance/topup adjusted + {self.pk}",
                                created_by=self.received_by,
                                kind=WalletEntryKind.TOPUP,
                            )
                        else:
                            acc.use_credit(
                                abs(delta),
                                advance_receipt_id=self.pk,
                                reference=self.transaction_ref or "TOPUP-ADJUST",
                                note=f"Advance/topup adjusted - {self.pk}",
                                created_by=self.received_by,
                                kind=WalletEntryKind.ADJUST,
                            )
                else:
                    if old and old_student_id:
                        old_student = Student.objects.filter(pk=old_student_id).first()
                        if old_student:
                            old_acc = StudentAccount.get_or_create_locked(old_student)
                            old_acc.use_credit(
                                old_amt,
                                advance_receipt_id=self.pk,
                                reference=self.transaction_ref or "TOPUP-MOVE-OUT",
                                note=f"Advance/topup moved away {self.pk}",
                                created_by=self.received_by,
                                kind=WalletEntryKind.ADJUST,
                            )

                    new_acc = StudentAccount.get_or_create_locked(self.student)
                    new_acc.add_credit(
                        new_amt,
                        advance_receipt_id=self.pk,
                        reference=self.transaction_ref or "TOPUP-MOVE-IN",
                        note=f"Advance/topup moved in {self.pk}",
                        created_by=self.received_by,
                        kind=WalletEntryKind.TOPUP,
                    )

            self._sync_linked_receipt()

        def _after_commit():
            _apply_credit_fifo(self.student)

        transaction.on_commit(_after_commit)

    def __str__(self):  # pragma: no cover
        return f"ADV-{self.pk} • {self.student} • {self.amount_received:,.0f}"


# ───────────────────────── delete hooks for wallet safety ─────────────────────────

@receiver(pre_delete, sender=Receipt, dispatch_uid="finance.receipt.predelete_generated_advances_v1")
def _delete_generated_advances_before_receipt_delete(sender, instance: Receipt, **_):
    """
    If a normal receipt had generated an overpayment topup, remove those first.
    Their delete hooks will reverse wallet and delete mirrored receipt.
    """
    if instance.payment_method == "CREDIT":
        return
    try:
        for adv in instance.generated_advances.all():
            adv.delete()
    except Exception:
        logger.exception("Failed deleting generated advances for receipt %s", instance.pk)


@receiver(pre_delete, sender=Receipt, dispatch_uid="finance.receipt.credit_refund_predelete_v4")
def _refund_wallet_on_credit_receipt_delete(sender, instance: Receipt, **_):
    if instance.payment_method != "CREDIT" or not instance.invoice_id:
        return
    try:
        with transaction.atomic():
            inv = instance.invoice
            student = inv.student if inv else None
            if not student:
                return
            amt = _r2(instance.amount_paid)
            if amt <= 0:
                return
            acc = StudentAccount.get_or_create_locked(student)
            acc.add_credit(
                amt,
                invoice_id=instance.invoice_id,
                receipt_id=instance.pk,
                reference=instance.transaction_reference or "WALLET-DELETE-REFUND",
                note=f"Refund because CREDIT receipt deleted ({instance.receipt_number or instance.pk})",
                created_by=instance.received_by,
                kind=WalletEntryKind.REFUND,
            )
    except Exception:
        logger.exception("Failed refunding wallet for deleted credit receipt %s", instance.pk)


@receiver(pre_delete, sender=AdvanceReceipt, dispatch_uid="finance.advance.delete_reverse_wallet_v3")
def _reverse_wallet_on_advance_delete(sender, instance: AdvanceReceipt, **_):
    try:
        with transaction.atomic():
            student = instance.student
            if not student:
                return
            amt = _r2(instance.amount_received)
            if amt <= 0:
                return
            acc = StudentAccount.get_or_create_locked(student)
            acc.use_credit(
                amt,
                advance_receipt_id=instance.pk,
                reference=instance.transaction_ref or "TOPUP-DELETE",
                note=f"Advance/topup deleted {instance.pk}",
                created_by=instance.received_by,
                kind=WalletEntryKind.ADJUST,
            )
    except Exception:
        logger.exception("Failed reversing wallet for deleted advance receipt %s", instance.pk)


@receiver(post_delete, sender=AdvanceReceipt, dispatch_uid="finance.advance.delete_linked_receipt_v3")
def _delete_linked_receipt_on_advance_delete(sender, instance: AdvanceReceipt, **_):
    rid = instance.linked_receipt_id
    if not rid:
        return
    try:
        Receipt.objects.filter(pk=rid).delete()
    except Exception:
        logger.exception("Failed deleting linked ledger receipt for advance receipt %s", instance.pk)


# ───────────────────────── signals: status / prev-balance / auto-credit ─────────────────────────

def _refresh_status(inv: Invoice | None) -> None:
    if not inv:
        return
    try:
        inv._update_status()
    except Exception:  # pragma: no cover
        logger.exception("Status refresh failed for invoice %s", getattr(inv, "pk", None))


def _recompute_prev_fields_for_student(student: Student | None) -> None:
    if not student:
        return
    try:
        from .services import InvoiceAllocator
        InvoiceAllocator(student).recompute_previous_balance_fields()
    except Exception:  # pragma: no cover
        logger.exception("Prev-balance recompute failed for student %s", getattr(student, "pk", None))


def _apply_credit_fifo(student: Student | None) -> None:
    if not student:
        return
    try:
        from .services import InvoiceAllocator
        InvoiceAllocator(student).apply_available_credit_to_all_open()
    except Exception:  # pragma: no cover
        logger.exception("Auto-credit apply failed for student %s", getattr(student, "pk", None))


@receiver(post_save, sender=Invoice, dispatch_uid="finance.invoice.created_v7")
def invoice_post_save(sender, instance: Invoice, created: bool, **kwargs):
    if not created:
        return

    def _after_commit():
        _recompute_prev_fields_for_student(instance.student)
        _apply_credit_fifo(instance.student)
        _refresh_status(instance)

    transaction.on_commit(_after_commit)


@receiver(post_save, sender=Receipt, dispatch_uid="finance.receipt.saved_v7")
def receipt_post_save(sender, instance: Receipt, created: bool, **kwargs):
    inv = instance.invoice

    def _after_commit():
        _refresh_status(inv)
        if inv:
            _recompute_prev_fields_for_student(inv.student)

    transaction.on_commit(_after_commit)


@receiver(post_delete, sender=Receipt, dispatch_uid="finance.receipt.deleted_v7")
def receipt_post_delete(sender, instance: Receipt, **kwargs):
    inv = instance.invoice

    def _after_commit():
        _refresh_status(inv)
        if inv:
            _recompute_prev_fields_for_student(inv.student)

    transaction.on_commit(_after_commit)


@receiver(post_save, sender=InvoiceItem, dispatch_uid="finance.invoiceitem.saved_v4")
def invoiceitem_post_save(sender, instance: InvoiceItem, **kwargs):
    inv = instance.invoice

    def _after_commit():
        _refresh_status(inv)
        if inv:
            _recompute_prev_fields_for_student(inv.student)

    transaction.on_commit(_after_commit)


@receiver(post_delete, sender=InvoiceItem, dispatch_uid="finance.invoiceitem.deleted_v4")
def invoiceitem_post_delete(sender, instance: InvoiceItem, **kwargs):
    inv = instance.invoice

    def _after_commit():
        _refresh_status(inv)
        if inv:
            _recompute_prev_fields_for_student(inv.student)

    transaction.on_commit(_after_commit)


# ───────────────────────── 5) UNIFORMS ─────────────────────────

class UniformType(models.Model):
    name = models.CharField(max_length=50, unique=True)
    price = models.DecimalField(max_digits=10, decimal_places=2)

    class Meta:
        ordering = ["name"]
        constraints = [
            CheckConstraint(check=Q(price__gte=0), name="uniform_price_non_negative"),
        ]

    def __str__(self):  # pragma: no cover
        return self.name


class Uniform(models.Model):
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name="uniforms")
    session = models.ForeignKey(AcademicSession, on_delete=models.CASCADE)
    term = models.ForeignKey(AcademicTerm, on_delete=models.CASCADE)
    student_class = models.ForeignKey(StudentClass, on_delete=models.CASCADE)
    uniform_type = models.ForeignKey(UniformType, on_delete=models.CASCADE)

    quantity = models.PositiveIntegerField(default=1)
    price = models.DecimalField(max_digits=10, decimal_places=2, editable=False, default=0)

    class Meta:
        ordering = ["student__surname", "uniform_type__name"]
        constraints = [
            CheckConstraint(check=Q(quantity__gt=0), name="uniform_quantity_positive"),
        ]

    def save(self, *args, **kwargs):
        self.price = _r2(_to_dec(self.uniform_type.price) * _to_dec(self.quantity))
        super().save(*args, **kwargs)

    def __str__(self):  # pragma: no cover
        return f"{self.student} – {self.uniform_type} × {self.quantity}"


class StudentUniform(models.Model):
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name="student_uniforms")
    session = models.ForeignKey(AcademicSession, on_delete=models.CASCADE)
    term = models.ForeignKey(AcademicTerm, on_delete=models.CASCADE)
    student_class = models.ForeignKey(StudentClass, on_delete=models.CASCADE)

    amount = models.DecimalField(max_digits=10, decimal_places=2)

    class Meta:
        ordering = ["student__surname"]
        constraints = [
            CheckConstraint(check=Q(amount__gte=0), name="student_uniform_amt_positive"),
            UniqueConstraint(
                fields=["student", "session", "term", "student_class"],
                name="uniq_student_uniform_payment",
            ),
        ]

    def __str__(self):  # pragma: no cover
        return f"{self.student} – {self.amount:,.0f}"