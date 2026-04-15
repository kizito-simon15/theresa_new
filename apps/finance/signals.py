# -*- coding: utf-8 -*-
"""
apps/finance/signals.py – v4 (Oct 2025)

Responsibilities
- After creating a student fee Invoice:
  • Compute and persist `balance_from_previous_install`.
  • Auto-apply any available student credit (FIFO across open invoices).
  • All follow-up DB writes are deferred to `transaction.on_commit` for safety.
- After creating/updating a SalaryInvoice:
  • Ensure/refresh routed SalaryApproval to the staff’s login account.
- After creating/updating/deleting a Receipt:
  • Refresh invoice status and recompute previous-balance field.
"""
from __future__ import annotations

import logging
from decimal import Decimal

from django.db import transaction
from django.db.models.signals import post_save, post_delete
from django.dispatch import receiver

from .models import Invoice, Receipt, SalaryInvoice
from .services import InvoiceAllocator
from .approvals_routing import ensure_approval_for_invoice

logger = logging.getLogger(__name__)

# ───────────────────────── helpers ─────────────────────────

def _recompute_prev_balance(inv: Invoice) -> None:
    try:
        alloc = InvoiceAllocator(inv.student)
        prev = alloc.previous_outstanding(session_id=inv.session_id, installment_id=inv.installment_id)
        if (inv.balance_from_previous_install or Decimal("0.00")) != prev:
            Invoice.objects.filter(pk=inv.pk).update(balance_from_previous_install=prev)
    except Exception:  # pragma: no cover
        logger.exception("Prev-balance recompute failed for invoice %s", inv.pk)

def _apply_credit_fifo(inv: Invoice) -> None:
    try:
        InvoiceAllocator(inv.student).apply_available_credit_to_all_open()
    except Exception:  # pragma: no cover
        logger.exception("Auto-credit apply failed for student %s", inv.student_id)

def _refresh_status(inv: Invoice) -> None:
    try:
        if hasattr(inv, "_update_status"):
            inv._update_status()
    except Exception:  # pragma: no cover
        logger.exception("Status refresh failed for invoice %s", inv.pk)

# ───────────────────────── invoice signals ─────────────────────────

@receiver(post_save, sender=Invoice, dispatch_uid="finance.invoice.created_v4")
def invoice_post_save(sender, instance: Invoice, created: bool, **kwargs):
    """On initial save, compute previous balance and auto-apply wallet credit."""
    if not created:
        return

    def _after_commit():
        _recompute_prev_balance(instance)
        _apply_credit_fifo(instance)
        _refresh_status(instance)

    transaction.on_commit(_after_commit)

# ───────────────────────── receipt signals ─────────────────────────

@receiver(post_save, sender=Receipt, dispatch_uid="finance.receipt.saved_v4")
def receipt_post_save(sender, instance: Receipt, created: bool, **kwargs):
    inv = instance.invoice

    def _after_commit():
        _refresh_status(inv)
        _recompute_prev_balance(inv)

    transaction.on_commit(_after_commit)

@receiver(post_delete, sender=Receipt, dispatch_uid="finance.receipt.deleted_v4")
def receipt_post_delete(sender, instance: Receipt, **kwargs):
    inv = instance.invoice

    def _after_commit():
        _refresh_status(inv)
        _recompute_prev_balance(inv)

    transaction.on_commit(_after_commit)

# ───────────────────────── salary invoices ─────────────────────────

@receiver(post_save, sender=SalaryInvoice, dispatch_uid="finance.salary_invoice.saved_v4")
def salary_invoice_post_save(sender, instance: SalaryInvoice, created: bool, **kwargs):
    """Ensure/refresh routed SalaryApproval for the slip's staff account."""
    def _after_commit():
        try:
            ensure_approval_for_invoice(instance)
        except Exception:  # pragma: no cover
            logger.exception("Salary approval routing failed for salary invoice %s", instance.pk)

    transaction.on_commit(_after_commit)
