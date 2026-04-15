# -*- coding: utf-8 -*-
"""
apps/finance/services.py – updated (Apr 2026)

Purpose
-------
Single source of truth for allocating student payments / credit:
- FIFO allocation across sessions + installments (natural order)
- Previous balance computation for a target (session, installment)
- Wallet credit application using CREDIT receipts
- Previous -> current -> later allocation for targeted invoice payments
- Safe helpers after invoice edits

IMPORTANT DESIGN
----------------
This service DOES NOT pre-deduct wallet directly.
It creates CREDIT receipts and lets Receipt.save() handle wallet mutation.

That keeps wallet ownership in models.py:
- StudentAccount.credit_balance = source of truth
- WalletEntry = immutable audit trail
- Receipt.save() = credit debit/refund enforcement
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date as Date
from decimal import Decimal, ROUND_HALF_UP
from typing import List, Optional, Tuple

from django.db import transaction
from django.utils import timezone

from apps.corecode.models import AcademicSession
from apps.staffs.models import Staff
from apps.students.models import Student

from .models import AdvanceReceipt, Invoice, Receipt, StudentAccount
from .utils import natural_position_maps

__all__ = ["InvoiceAllocator", "AllocationMeta"]

DEC2 = Decimal("0.01")


def _r2(v) -> Decimal:
    try:
        return Decimal(v or 0).quantize(DEC2, ROUND_HALF_UP)
    except Exception:
        return Decimal("0.00")


def _clamp_pos(v: Decimal) -> Decimal:
    return _r2(max(Decimal("0.00"), _r2(v)))


@dataclass(frozen=True)
class AllocationMeta:
    date: Optional[Date]
    payment_method: str
    transaction_reference: str
    comment: str
    received_by: Optional[Staff]


class InvoiceAllocator:
    """
    Allocation engine bound to a single student.
    """

    CREDIT_TX_REF = "CREDIT-AUTO"

    def __init__(self, student: Student):
        if not isinstance(student, Student):
            raise TypeError("InvoiceAllocator requires a Student instance.")
        self.student = student
        self._sess_ids, self._inst_ids, self._sess_pos, self._inst_pos = natural_position_maps()
        self._big = 10_000_000
        self._sess_pos = self._sess_pos or {}
        self._inst_pos = self._inst_pos or {}

    # ───────────────────────── ordering helpers ─────────────────────────

    def _pos_s(self, sid) -> int:
        return int(self._sess_pos.get(str(sid), self._big))

    def _pos_i(self, iid) -> int:
        return int(self._inst_pos.get(str(iid), self._big))

    def _sort_key(self, inv: Invoice) -> Tuple[int, int, int]:
        inv_id = int(getattr(inv, "id", 0) or 0)
        return (
            self._pos_s(getattr(inv, "session_id", None)),
            self._pos_i(getattr(inv, "installment_id", None)),
            inv_id,
        )

    # ───────────────────────── invoice math helpers ─────────────────────────

    def _expected(self, inv: Invoice) -> Decimal:
        if hasattr(inv, "expected_amount") and callable(inv.expected_amount):
            return _r2(inv.expected_amount())
        for f in ("amount", "total", "total_amount", "expected", "expected_total"):
            if hasattr(inv, f):
                return _r2(getattr(inv, f) or 0)
        return Decimal("0.00")

    def _paid(self, inv: Invoice) -> Decimal:
        if hasattr(inv, "amount_paid") and callable(inv.amount_paid):
            return _r2(inv.amount_paid())
        for f in ("paid_amount", "amount_paid", "total_paid"):
            if hasattr(inv, f) and not callable(getattr(inv, f)):
                return _r2(getattr(inv, f) or 0)
        if hasattr(inv, "receipts"):
            try:
                return _r2(sum((_r2(r.amount_paid) for r in inv.receipts.all()), Decimal("0.00")))
            except Exception:
                return Decimal("0.00")
        return Decimal("0.00")

    def _balance(self, inv: Invoice) -> Decimal:
        if hasattr(inv, "balance") and callable(inv.balance):
            return _r2(inv.balance())
        return _clamp_pos(self._expected(inv) - self._paid(inv))

    def _update_status_if_possible(self, inv: Invoice) -> None:
        if hasattr(inv, "_update_status") and callable(inv._update_status):
            inv._update_status()
            return
        if hasattr(inv, "is_closed"):
            new_closed = self._balance(inv) <= Decimal("0.00")
            try:
                if bool(inv.is_closed) != bool(new_closed):
                    inv.is_closed = new_closed
                    inv.save(update_fields=["is_closed"])
            except Exception:
                pass

    # ───────────────────────── queryset helpers ─────────────────────────

    def _open_invoices(self, *, lock: bool = False) -> List[Invoice]:
        qs = Invoice.objects.filter(student=self.student, is_closed=False).select_related(
            "session", "installment"
        )
        if lock:
            qs = qs.select_for_update()
        return sorted(list(qs), key=self._sort_key)

    def _invoices_before(self, session_id, installment_id, *, lock: bool = False) -> List[Invoice]:
        """
        All invoices before target cycle in natural session/installment order.
        """
        target_s = self._pos_s(session_id)
        target_i = self._pos_i(installment_id)

        qs = Invoice.objects.filter(student=self.student).select_related("session", "installment")
        if lock:
            qs = qs.select_for_update()

        out: List[Invoice] = []
        for inv in qs:
            inv_s = self._pos_s(inv.session_id)
            inv_i = self._pos_i(inv.installment_id)
            if (inv_s < target_s) or (inv_s == target_s and inv_i < target_i):
                out.append(inv)

        return sorted(out, key=self._sort_key)

    def _invoices_after(self, session_id, installment_id, *, lock: bool = False) -> List[Invoice]:
        """
        All invoices after target cycle in natural session/installment order.
        """
        target_s = self._pos_s(session_id)
        target_i = self._pos_i(installment_id)

        qs = Invoice.objects.filter(student=self.student).select_related("session", "installment")
        if lock:
            qs = qs.select_for_update()

        out: List[Invoice] = []
        for inv in qs:
            inv_s = self._pos_s(inv.session_id)
            inv_i = self._pos_i(inv.installment_id)
            if (inv_s > target_s) or (inv_s == target_s and inv_i > target_i):
                out.append(inv)

        return sorted(out, key=self._sort_key)

    def _route_relative_to_invoice(self, current_invoice: Invoice, *, lock: bool = False) -> Tuple[List[Invoice], List[Invoice], List[Invoice]]:
        """
        Build previous / current / later route relative to target invoice
        using full natural order across sessions + installments.
        """
        if lock:
            current = (
                Invoice.objects.select_for_update()
                .select_related("session", "installment")
                .get(pk=current_invoice.pk)
            )
        else:
            current = (
                Invoice.objects.select_related("session", "installment")
                .get(pk=current_invoice.pk)
            )

        current_key = self._sort_key(current)

        qs = Invoice.objects.filter(student=self.student).select_related("session", "installment")
        if lock:
            qs = qs.select_for_update()

        previous: List[Invoice] = []
        later: List[Invoice] = []
        current_bucket: List[Invoice] = [current]

        for inv in qs:
            if inv.pk == current.pk:
                continue

            key = self._sort_key(inv)
            if key < current_key:
                previous.append(inv)
            elif key > current_key:
                later.append(inv)

        previous.sort(key=self._sort_key)
        later.sort(key=self._sort_key)

        return previous, current_bucket, later

    def _lock_account(self) -> StudentAccount:
        account, _ = StudentAccount.objects.select_for_update().get_or_create(student=self.student)
        return account

    # ───────────────────────── low-level allocation helpers ─────────────────────────

    def _create_receipt(
        self,
        *,
        inv: Invoice,
        amount: Decimal,
        meta: AllocationMeta,
    ) -> None:
        amount = _r2(amount)
        if amount <= 0:
            return

        Receipt.objects.create(
            invoice=inv,
            amount_paid=amount,
            date_paid=(meta.date or timezone.localdate()),
            payment_method=meta.payment_method,
            transaction_reference=meta.transaction_reference or "",
            comment=meta.comment or "",
            received_by=meta.received_by,
        )

    def _alloc_to_invoice(self, inv: Invoice, amount: Decimal, meta: AllocationMeta) -> Decimal:
        """
        Allocate up to 'amount' to one invoice and return leftover.
        """
        amount = _r2(amount)
        if amount <= 0:
            return Decimal("0.00")

        need = self._balance(inv)
        if need <= 0:
            self._update_status_if_possible(inv)
            return amount

        pay = _r2(min(amount, need))
        if pay <= 0:
            return amount

        self._create_receipt(inv=inv, amount=pay, meta=meta)

        try:
            inv.refresh_from_db()
        except Exception:
            pass
        self._update_status_if_possible(inv)

        return _r2(amount - pay)

    def _credit_available(self) -> Decimal:
        acc = self._lock_account()
        return _r2(acc.credit_balance or 0)

    def _push_leftover_to_wallet(
        self,
        amount: Decimal,
        *,
        date: Optional[Date],
        payment_method: str,
        transaction_reference: str,
        comment: str,
        received_by: Optional[Staff],
    ) -> Decimal:
        amount = _r2(amount)
        if amount <= 0:
            return Decimal("0.00")

        AdvanceReceipt.objects.create(
            student=self.student,
            amount_received=amount,
            date_received=(date or timezone.localdate()),
            payment_method=payment_method,
            transaction_ref=transaction_reference or "",
            comment=(comment or "Overpayment / leftover routed to wallet")[:200],
            received_by=received_by,
        )
        return amount

    # ───────────────────────── public API ─────────────────────────

    def previous_outstanding(self, *, session_id, installment_id) -> Decimal:
        total_expected = Decimal("0.00")
        total_paid = Decimal("0.00")

        for inv in self._invoices_before(session_id, installment_id, lock=False):
            total_expected += self._expected(inv)
            total_paid += self._paid(inv)

        return _clamp_pos(total_expected - total_paid)

    @transaction.atomic
    def allocate_fifo(
        self,
        amount: Decimal,
        *,
        date: Optional[Date] = None,
        payment_method: str = "CASH",
        transaction_reference: str = "",
        comment: str = "",
        received_by: Optional[Staff] = None,
        apply_wallet_first: bool = False,
    ) -> Decimal:
        """
        Allocate bulk payment across all open invoices in FIFO order.
        Any leftover is routed to wallet as AdvanceReceipt.
        """
        amt = _r2(amount)
        if amt <= 0:
            return Decimal("0.00")

        if apply_wallet_first:
            self.apply_available_credit_to_all_open(
                date=date,
                comment="Auto-applied from student credit before FIFO cash allocation",
            )

        meta = AllocationMeta(
            date=date,
            payment_method=payment_method,
            transaction_reference=transaction_reference or "",
            comment=comment or "Bulk payment (FIFO)",
            received_by=received_by,
        )

        for inv in self._open_invoices(lock=True):
            if amt <= 0:
                break
            if self._balance(inv) <= 0:
                continue
            amt = self._alloc_to_invoice(inv, amt, meta)

        leftover = _r2(amt)
        if leftover > 0:
            self._push_leftover_to_wallet(
                leftover,
                date=date,
                payment_method=payment_method,
                transaction_reference=transaction_reference,
                comment="Overpayment from FIFO allocation",
                received_by=received_by,
            )

        return leftover

    @transaction.atomic
    def allocate_previous_then_current(
        self,
        amount: Decimal,
        *,
        current_invoice: Invoice,
        date: Optional[Date] = None,
        payment_method: str = "CASH",
        transaction_reference: str = "",
        comment: str = "",
        received_by: Optional[Staff] = None,
        apply_wallet_first: bool = False,
    ) -> Decimal:
        """
        Payment intended for a specific invoice:
        1) clear ALL previous debts across earlier sessions/installments
        2) pay current invoice
        3) then later invoices in natural order
        Any leftover goes to wallet.
        """
        if not isinstance(current_invoice, Invoice):
            raise TypeError("current_invoice must be an Invoice instance.")

        amt = _r2(amount)
        if amt <= 0 and not apply_wallet_first:
            return Decimal("0.00")

        previous, current_bucket, later = self._route_relative_to_invoice(current_invoice, lock=True)

        current_invoice = current_bucket[0]

        if apply_wallet_first:
            self.apply_available_credit_previous_then_current(
                current_invoice=current_invoice,
                date=date,
                comment="Auto-applied from student credit (previous -> current -> later)",
            )

        meta_prev = AllocationMeta(
            date=date,
            payment_method=payment_method,
            transaction_reference=transaction_reference or "",
            comment=(comment or "").strip() or "Covers previous balance",
            received_by=received_by,
        )
        meta_cur = AllocationMeta(
            date=date,
            payment_method=payment_method,
            transaction_reference=transaction_reference or "",
            comment=(comment or "").strip() or "Payment for current invoice",
            received_by=received_by,
        )
        meta_later = AllocationMeta(
            date=date,
            payment_method=payment_method,
            transaction_reference=transaction_reference or "",
            comment=(comment or "").strip() or "Payment routed to later invoice",
            received_by=received_by,
        )

        for inv in previous:
            if amt <= 0:
                break
            if self._balance(inv) <= 0:
                continue
            amt = self._alloc_to_invoice(inv, amt, meta_prev)

        if amt > 0 and self._balance(current_invoice) > 0:
            amt = self._alloc_to_invoice(current_invoice, amt, meta_cur)

        for inv in later:
            if amt <= 0:
                break
            if self._balance(inv) <= 0:
                continue
            amt = self._alloc_to_invoice(inv, amt, meta_later)

        leftover = _r2(amt)
        if leftover > 0:
            self._push_leftover_to_wallet(
                leftover,
                date=date,
                payment_method=payment_method,
                transaction_reference=transaction_reference,
                comment="Overpayment from previous/current allocation",
                received_by=received_by,
            )

        return leftover

    # ───────────────────────── wallet / credit helpers ─────────────────────────

    @transaction.atomic
    def apply_credit_to_invoice(
        self,
        *,
        invoice: Invoice,
        amount: Optional[Decimal] = None,
        date: Optional[Date] = None,
        comment: str = "Applied from student credit",
    ) -> Decimal:
        """
        Apply wallet credit to one invoice as a CREDIT receipt.
        Wallet mutation happens in Receipt.save().
        """
        if not isinstance(invoice, Invoice):
            raise TypeError("invoice must be an Invoice instance.")

        inv = Invoice.objects.select_for_update().get(pk=invoice.pk)
        need = self._balance(inv)
        if need <= 0:
            self._update_status_if_possible(inv)
            return Decimal("0.00")

        available = self._credit_available()
        if available <= 0:
            return Decimal("0.00")

        cap = _r2(amount) if amount is not None else need
        cap = _r2(min(cap, need, available))
        if cap <= 0:
            return Decimal("0.00")

        meta = AllocationMeta(
            date=date,
            payment_method="CREDIT",
            transaction_reference=self.CREDIT_TX_REF,
            comment=comment,
            received_by=None,
        )
        leftover = self._alloc_to_invoice(inv, cap, meta)
        applied = _r2(cap - leftover)
        return applied

    @transaction.atomic
    def apply_available_credit_to_all_open(
        self,
        *,
        date: Optional[Date] = None,
        comment: str = "Auto-applied from student credit",
    ) -> Decimal:
        """
        Apply available wallet credit across all open invoices in FIFO order.
        """
        applied_total = Decimal("0.00")

        for inv in self._open_invoices(lock=True):
            available = self._credit_available()
            if available <= 0:
                break

            need = self._balance(inv)
            if need <= 0:
                continue

            use = _r2(min(need, available))
            if use <= 0:
                break

            applied = self.apply_credit_to_invoice(
                invoice=inv,
                amount=use,
                date=date,
                comment=comment,
            )
            if applied <= 0:
                break

            applied_total += applied

        return _r2(applied_total)

    @transaction.atomic
    def apply_available_credit_previous_then_current(
        self,
        *,
        current_invoice: Invoice,
        date: Optional[Date] = None,
        comment: str = "Auto-applied from student credit (previous -> current -> later)",
    ) -> Decimal:
        """
        Apply wallet credit in previous -> current -> later order
        across full session/installment natural order.
        """
        if not isinstance(current_invoice, Invoice):
            raise TypeError("current_invoice must be an Invoice instance.")

        if self._credit_available() <= 0:
            return Decimal("0.00")

        previous, current_bucket, later = self._route_relative_to_invoice(current_invoice, lock=True)
        route = previous + current_bucket + later

        applied_total = Decimal("0.00")

        for inv in route:
            available = self._credit_available()
            if available <= 0:
                break

            need = self._balance(inv)
            if need <= 0:
                continue

            use = _r2(min(need, available))
            if use <= 0:
                break

            applied = self.apply_credit_to_invoice(
                invoice=inv,
                amount=use,
                date=date,
                comment=comment,
            )
            if applied <= 0:
                break

            applied_total += applied

        return _r2(applied_total)

    # ───────────────────────── maintenance helpers ─────────────────────────

    @transaction.atomic
    def recompute_previous_balance_fields(self) -> int:
        """
        Recalculate Invoice.balance_from_previous_install for this student.
        Safe no-op if the field is absent.
        """
        if not hasattr(Invoice, "balance_from_previous_install"):
            return 0

        updated = 0
        invs = list(
            Invoice.objects.filter(student=self.student).select_related("session", "installment")
        )
        invs.sort(key=self._sort_key)

        for inv in invs:
            prev = self.previous_outstanding(
                session_id=inv.session_id,
                installment_id=inv.installment_id,
            )
            current_stored = _r2(getattr(inv, "balance_from_previous_install", 0) or 0)
            if prev != current_stored:
                Invoice.objects.filter(pk=inv.pk).update(balance_from_previous_install=prev)
                updated += 1

        return updated

    @transaction.atomic
    def repair_after_invoice_edit(
        self,
        invoice: Invoice,
        *,
        move_overpayment_to_wallet: bool = True,
    ) -> Decimal:
        """
        Safety helper after invoice amount/items change.

        If invoice becomes overpaid:
        - reduce newest non-CREDIT receipt(s)
        - move the overpaid difference into wallet as AdvanceReceipt
        """
        if not isinstance(invoice, Invoice):
            raise TypeError("invoice must be an Invoice instance.")

        inv = Invoice.objects.select_for_update().get(pk=invoice.pk)

        self._update_status_if_possible(inv)
        try:
            inv.refresh_from_db()
        except Exception:
            pass

        expected = self._expected(inv)
        paid = self._paid(inv)
        over = _r2(paid - expected)

        if over <= 0 or not move_overpayment_to_wallet:
            return Decimal("0.00")

        remaining = over
        qs = (
            Receipt.objects.filter(invoice=inv)
            .exclude(payment_method="CREDIT")
            .order_by("-date_paid", "-id")
        )
        receipts = list(qs)
        changed_any = False

        for r in receipts:
            if remaining <= 0:
                break

            current_amt = _r2(r.amount_paid)
            take = min(current_amt, remaining)
            new_amt = _r2(current_amt - take)

            if new_amt <= 0:
                r.delete()
            else:
                r.amount_paid = new_amt
                try:
                    r.save(update_fields=["amount_paid", "updated_at"])
                except Exception:
                    r.save(update_fields=["amount_paid"])

            remaining = _r2(remaining - take)
            changed_any = True

        moved = _r2(over - remaining)
        if moved > 0:
            self._push_leftover_to_wallet(
                moved,
                date=timezone.localdate(),
                payment_method="CASH",
                transaction_reference="INVOICE-REPAIR",
                comment=f"Overpayment moved to wallet after invoice edit {getattr(inv, 'invoice_number', inv.pk)}",
                received_by=None,
            )

        if changed_any:
            try:
                inv.refresh_from_db()
            except Exception:
                pass
            self._update_status_if_possible(inv)

        return _r2(moved)