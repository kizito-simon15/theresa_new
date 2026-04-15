# apps/finance/approvals_routing.py
from __future__ import annotations

from typing import Optional, Tuple, List
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from accounts.utils import user_for_staff  # <- your helper
from .models import SalaryInvoice, SalaryApproval, SalaryApprovalStatus


def resolve_approver_for_invoice(inv: SalaryInvoice):
    """
    Given a SalaryInvoice, find the login account that belongs to its Staff.
    Returns a CustomUser subclass instance (TeacherUser/HeadTeacherUser/…)
    or None if there is no system account for that staff yet.
    """
    staff = getattr(inv, "staff", None)
    return user_for_staff(staff)  # may be None


@transaction.atomic
def ensure_approval_for_invoice(inv: SalaryInvoice) -> Tuple[SalaryApproval, bool]:
    """
    Make sure there is a SalaryApproval row for this invoice and that it is
    assigned to the right approver (the account tied to the invoice.staff).

    Returns: (approval, created)
    """
    approver = resolve_approver_for_invoice(inv)
    fp = inv.fingerprint() if hasattr(inv, "fingerprint") else ""

    appr, created = SalaryApproval.objects.select_for_update().get_or_create(
        invoice=inv,
        defaults=dict(
            approver=approver,
            status=SalaryApprovalStatus.PENDING,
            slip_fingerprint=fp,
        ),
    )

    to_update: List[str] = []

    # If the approver mapping changed (e.g., account replaced), update it.
    ap_id = getattr(approver, "id", None)
    if appr.approver_id != ap_id:
        appr.approver = approver
        to_update.append("approver")

    # If the slip changed since last time, reset to PENDING and refresh fp.
    if fp and appr.slip_fingerprint != fp:
        appr.status = SalaryApprovalStatus.PENDING
        appr.decided_at = None
        appr.slip_fingerprint = fp
        to_update.extend(["status", "decided_at", "slip_fingerprint"])

    if to_update:
        appr.save(update_fields=to_update)

    return appr, created


def backfill_missing_approvals(qs: Optional["models.QuerySet[SalaryInvoice]"] = None) -> int:
    """
    Create approvals for any invoices that don't have them yet.
    Returns the number of approvals created/updated.
    """
    if qs is None:
        qs = SalaryInvoice.objects.all()

    changed = 0
    # Be efficient when scanning lots of rows.
    qs = qs.select_related("staff")
    for inv in qs.iterator():
        _, created = ensure_approval_for_invoice(inv)
        if created:
            changed += 1
    return changed
